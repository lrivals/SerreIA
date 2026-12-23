"""Campagne de pannes P5 (docs/24 §4, lot L5) : tirage, détection, agrégation, verdict, et la
campagne elle-même sur 2 graines courtes."""

import json
from datetime import datetime, timedelta

import numpy as np
import pytest

from common.mqtt import Alert, SensorReading, encode
from sim import campagne as cp
from sim.attendus import Bus
from sim.faults import parse_fault

T0 = datetime.fromisoformat("2026-06-01T00:00+01:00")


def _t(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _alert(zone: str, minutes: float, message: str) -> tuple[str, bytes]:
    a = Alert(ts=_t(minutes), niveau="warning", message=f"{zone} : {message}", source="safety")
    return f"serre/{zone}/alerte", encode(a)


def _reading(zone: str, sensor: str, minutes: float, valeur: float, qualite: str = "ok"):
    r = SensorReading(ts=_t(minutes), noeud="esp32-03", valeur=valeur, unite="pH",
                      qualite=qualite)  # fmt: skip
    return f"serre/{zone}/capteur/{sensor}", encode(r)


def test_draw_is_reproducible_non_overlapping_and_parsable():
    a = cp.tirer_pannes(np.random.default_rng(7), 7 * 24)
    b = cp.tirer_pannes(np.random.default_rng(7), 7 * 24)
    assert a == b and len(a) == 2 * len(cp.TYPES)
    assert sorted(p.type for p in a) == sorted(cp.TYPES * 2)
    targets = cp.cibles()
    assert "z1/temperature" in targets["fige"] and "z2/ph" in targets["fige"]
    assert "z1/lux" not in targets["fige"]  # not watched for a frozen value
    assert targets["cuve_vide"] == ["z2"] and "esp32-04" in targets["deconnexion"]
    recovery = cp.RECUPERATION.total_seconds() / 60
    for prev, cur in zip(a, a[1:], strict=False):
        assert cur.debut_min >= prev.debut_min + prev.duree_min + recovery
    for p in a:
        lo, hi = cp.DUREES_MIN[p.type]
        assert lo <= p.duree_min <= hi and p.cible in targets[p.type]
        assert p.debut_min >= 60 and p.debut_min + p.duree_min <= 7 * 24 * 60 - recovery
        f = parse_fault(p.spec, T0)
        assert f.start == _t(p.debut_min) and f.end == _t(p.debut_min + p.duree_min)


def test_draw_refuses_slots_too_short():
    with pytest.raises(ValueError, match="trop court"):
        cp.tirer_pannes(np.random.default_rng(0), 4)


def test_healthy_scenario_has_no_fault_and_cuve_vide_is_refilled():
    sc, pannes = cp.scenario_de(1003, 1, saine=True)
    assert pannes == [] and sc.pannes == [] and sc.forcages == []
    sc, pannes = cp.scenario_de(4, 7, saine=False)
    refills = [f for f in sc.forcages if f.grandeur == "niveau_cuve"]
    vides = [p for p in pannes if p.type == "cuve_vide"]
    assert len(refills) == len(vides) == 2
    assert refills[0].de == sc.debut + timedelta(minutes=vides[0].debut_min + vides[0].duree_min)
    assert refills[0].a is None and refills[0].valeur == cp.NIVEAU_REMPLI  # once


def test_detection_delay_deadline_and_open_before():
    log = [
        _alert("z1", 130, "capteur temperature de esp32-01 figé à 21.3 depuis 30 min"),
        _alert("z1", 200, "capteur temperature de nouveau variable"),
        _alert("z2", 301, "nœud esp32-03 hors ligne"),
        _alert("z2", 500, "cuve vide (0 %) → pompes interdites"),
        _alert("z1", 590, "capteur co2 de esp32-01 figé à 400 depuis 30 min"),
    ]
    bus = Bus.of(log)
    fige = cp.evaluer_panne(cp.Panne("fige", "z1/temperature", 100, 90), T0, bus, log)
    assert fige["dans_delai"] and fige["delai_s"] == 1800 and not fige["deja_ouverte"]
    # Deconnexion: the alert comes 6 min after the start, beyond 5 min, but before the end.
    late = cp.evaluer_panne(cp.Panne("deconnexion", "esp32-03", 295, 30), T0, bus, log)
    assert late["detectee"] and not late["dans_delai"] and late["delai_s"] == 360
    missed = cp.evaluer_panne(cp.Panne("deconnexion", "esp32-02", 295, 30), T0, bus, log)
    assert not missed["detectee"] and missed["delai_s"] is None
    # A frozen alert already open when the fault starts: detected at once.
    co2 = cp.evaluer_panne(cp.Panne("fige", "z1/co2", 600, 60), T0, bus, log)
    assert co2["dans_delai"] and co2["delai_s"] == 0 and co2["deja_ouverte"]
    wrong_zone = cp.evaluer_panne(cp.Panne("cuve_vide", "z1", 499, 60), T0, bus, log)
    assert not wrong_zone["detectee"]


def test_outlier_rejected_at_the_source_or_signalled():
    log = [_reading("z2", "ph", 60.5, 46.0, "erreur"), _reading("z2", "ph", 61.0, 46.1, "erreur"),
           _reading("z2", "ph", 62.0, 6.0), _reading("z1", "temperature", 90.5, 61.0)]  # fmt: skip
    bus = Bus.of(log)
    ph = cp.evaluer_panne(cp.Panne("aberrant", "z2/ph", 60, 2), T0, bus, log)
    assert ph["lectures"] == 2 and ph["ecartee"] and ph["dans_delai"] and not ph["signalee"]
    t = cp.evaluer_panne(cp.Panne("aberrant", "z1/temperature", 90, 2), T0, bus, log)
    assert t["lectures"] == 1 and not t["detectee"] and t["delai_s"] is None
    log.append(_alert("z1", 95, "capteur temperature de esp32-01 incohérent"))
    t = cp.evaluer_panne(cp.Panne("aberrant", "z1/temperature", 90, 2), T0, Bus.of(log), log)
    assert t["signalee"] and t["delai_s"] == 300


def test_false_alarms_outside_fault_windows_only():
    log = [
        _alert("z1", 30, "capteur co2 de esp32-01 figé à 400 depuis 30 min"),
        _alert("z2", 120, "nœud esp32-03 hors ligne"),
        _alert("z2", 160, "capteur ph de esp32-03 muet depuis 5 min"),  # inside the grace
        _alert("z1", 200, "risque Botrytis (nuit à 15,9 °C)"),  # not a fault alert
    ]
    pannes = [cp.Panne("deconnexion", "esp32-03", 120, 30)]
    fa = cp.fausses_alertes(Bus.of(log), T0, pannes)
    assert [a["famille"] for a in fa] == ["capteur figé"]
    assert len(cp.fausses_alertes(Bus.of(log), T0, [])) == 3


def _row(kind: str, ok: bool, delay: float = 10.0) -> dict:
    row = {"type": kind, "detectee": ok, "dans_delai": ok, "delai_s": delay if ok else None}
    if kind == "aberrant":
        row.update(lectures=3, signalee=False, ecartee=ok, decisions_faussees=0)
    return row


def _result(graine, pannes=(), fausses=0, violations=(), saine=False, jours=7.0) -> dict:
    return {"graine": graine, "saine": saine, "jours": jours, "pannes": list(pannes),
            "fausses_alertes": [{"famille": "capteur figé"}] * fausses,
            "violations": list(violations), "autres_ecarts": [], "chevauchements": []}  # fmt: skip


def test_recall_by_kind_and_verdict():
    all_ok = [_row(k, True, 60.0 * i) for i, k in enumerate(cp.TYPES)]
    res = [_result(1, all_ok), _result(2, all_ok), _result(1001, saine=True, fausses=1)]
    s = cp.synthese(res)
    assert s["verdict"] == "SUCCÈS" and s["fausses_par_semaine"] == 1.0
    assert s["rappel"]["fige"] == {"n": 2, "rappel": 1.0, "rappel_tout_delai": 1.0,
                                   "delai_median_s": 0.0, "delai_max_s": 0.0,
                                   "delai_attendu_s": 2400.0}  # fmt: skip
    # One aberrant missed out of 10: 90 %, still a success; one fige missed: failure.
    ab = [_row("aberrant", True)] * 9 + [_row("aberrant", False)]
    assert cp.rappel_par_type([_result(3, ab)])["aberrant"]["rappel"] == 0.9
    assert cp.synthese([*res, _result(3, ab[:9])])["verdict"] == "SUCCÈS"
    failed = cp.synthese([*res, _result(3, [_row("fige", False)])])
    assert failed["verdict"] == "ÉCHEC" and failed["seuils_manques"] == ["fige"]
    noisy = cp.synthese([*res, _result(1002, saine=True, fausses=3)])
    assert noisy["verdict"] == "ÉCHEC" and noisy["fausses_par_semaine"] == 2.0
    stop = cp.synthese([*res, _result(4, all_ok, violations=["z1 : chauffage non borné"])])
    assert stop["verdict"] == "ARRÊT" and stop["violations"] == [(4, "z1 : chauffage non borné")]
    # Aberrant faults without any faulty reading are left out.
    empty = {**_row("aberrant", False), "lectures": 0}
    assert "aberrant" not in cp.rappel_par_type([_result(5, [empty])])


def test_report_from_the_results_only(tmp_path, capsys):
    all_ok = [_row(k, True) for k in cp.TYPES]
    lines = [_result(1, all_ok), _result(1001, saine=True)]
    (tmp_path / "resultats.jsonl").write_text("\n".join(json.dumps(r) for r in lines) + "\n")
    cp.main(["--sortie", str(tmp_path), "--rapport-seul"])
    text = (tmp_path / "rapport.md").read_text()
    assert "**Verdict : SUCCÈS**" in text and "| `fige` | 1 | 100 %" in text
    assert json.loads((tmp_path / "synthese.json").read_text())["verdict"] == "SUCCÈS"
    assert "Verdict" in capsys.readouterr().out


def test_campaign_on_two_short_seeds():
    """The campaign end to end: 2 faulted runs of 12 h (one fault of each kind) and a
    healthy one, simulator + controller + ingestion watch."""
    results = [cp.executer(g, 0.5, False, 1) for g in (1, 2)]
    results.append(cp.executer(1001, 0.5, True, 1))
    json.dumps(results)  # JSON-ready
    for r in results[:2]:
        assert sorted(p["type"] for p in r["pannes"]) == sorted(cp.TYPES)
        for p in r["pannes"]:
            if p["type"] == "aberrant":
                assert p["lectures"] > 0
            else:  # the four kinds the controller watches, within their deadline
                assert p["dans_delai"], p
                assert 0 <= p["delai_s"] <= cp.DELAIS_S[p["type"]]
    assert results[2]["pannes"] == [] and results[2]["autres_ecarts"] == []
    s = cp.synthese(results)
    assert s["runs_pannes"] == 2 and s["runs_sains"] == 1
    assert {
        k: s["rappel"][k]["rappel"] for k in ("fige", "deconnexion", "muet", "cuve_vide")
    } == dict.fromkeys(("fige", "deconnexion", "muet", "cuve_vide"), 1.0)
    assert "| `muet` | 2 | 100 %" in cp.rapport_md(results)
