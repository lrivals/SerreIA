"""Leaf wetness threshold per zone and its calibration on observations (docs/22 L6)."""

from datetime import timedelta

import numpy as np
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.config.export import build_config
from backend.db import models as m
from backend.humectation import (
    MARGE,
    SEUILS,
    Episode,
    calibrate,
    coverage,
    episodes,
    estimated_hours,
)
from edge.controller.config import RisqueCfg, SerreCfg
from edge.controller.risk import mildew_risk
from edge.controller.state import GreenhouseState
from tools.calibrer_humectation import report

from .api_utils import make_api
from .backend_utils import T0
from .controller_utils import ctx, feed, greenhouse

H = timedelta(hours=1)
MIN = timedelta(minutes=1)


def night(debut, seuil: float, heures: float, step=5 * MIN, bruit: float = 0.0, seed: int = 0):
    """HR around a wet spell: rises at 4 %/h, crosses `seuil` at `debut` and again, going
    down, `heures` later. The spell observed with that threshold is exactly the spell."""
    fin = debut + heures * H
    rng = np.random.default_rng(seed)
    out, t = [], debut - MARGE
    while t < fin + MARGE:
        up, down = (t - debut) / H, (fin - t) / H
        out.append((t, float(seuil + 4 * min(up, down) + rng.normal(0, bruit))))
        t += step
    return Episode(debut, fin), out


# --- pairs of observations ---


def test_observations_make_spells():
    o = [(T0, "mouillee"), (T0 + H, "mouillee"), (T0 + 5 * H, "seche"), (T0 + 6 * H, "seche"),
         (T0 + 24 * H, "mouillee"), (T0 + 30 * H, "seche"), (T0 + 48 * H, "mouillee")]  # fmt: skip
    eps = episodes(reversed(o))
    assert [e.heures for e in eps] == [5, 6]  # first wet kept, dry alone and open spell ignored


def test_a_forgotten_dry_leaves_no_spell_of_several_days():
    o = [(T0, "mouillee"), (T0 + 72 * H, "seche"), (T0 + 80 * H, "mouillee"),
         (T0 + 140 * H, "mouillee"), (T0 + 146 * H, "seche")]  # fmt: skip
    assert [e.heures for e in episodes(o)] == [6]


# --- estimation and calibration ---


def test_estimated_hours_is_the_time_above_the_threshold():
    ep, points = night(T0, 90, 8)
    assert estimated_hours(points, 90, ep) == pytest.approx(8, abs=0.1)
    assert estimated_hours(points, 86, ep) == pytest.approx(10, abs=0.1)  # 1 h more each side
    assert estimated_hours(points, 100, ep) == pytest.approx(3, abs=0.1)
    assert estimated_hours(points, 107, ep) == 0
    # A wet period of another moment of the window is not this spell.
    apart = [(T0 - 5 * H, 95.0), (T0 - 5 * H + 5 * MIN, 50.0), *[p for p in points if p[0] >= T0]]
    assert estimated_hours(apart, 90, ep) == pytest.approx(8, abs=0.1)


def test_a_silent_sensor_does_not_count_as_wet():
    ep, points = night(T0, 90, 8)
    muted = [p for p in points if not T0 + H < p[0] < T0 + 7 * H]
    assert coverage(points, ep) == pytest.approx(1)
    assert coverage(muted, ep) < 0.35
    r = calibrate([(ep, muted)] * 6, 90)
    assert r["episodes"] == 6 and r["episodes_utilisables"] == 0
    assert r["recommande"] is None and r["seuils"] == []


@pytest.mark.parametrize("seuil", [82, 85, 92])
@pytest.mark.parametrize("bruit", [0.0, 1.0])
def test_the_threshold_of_the_site_is_found_again(seuil, bruit):
    spells = [night(T0 + i * 24 * H, seuil, 5 + i, bruit=bruit, seed=i) for i in range(6)]
    r = calibrate(spells, 90)
    assert abs(r["recommande"] - seuil) <= (1 if bruit else 0)
    assert r["fiable"] and r["erreur_mediane_h"] < 1
    assert [x["seuil"] for x in r["seuils"]] == list(SEUILS)


def test_no_threshold_under_five_spells_and_doubt_at_the_ends():
    spells = [night(T0 + i * 24 * H, 85, 6) for i in range(5)]
    assert calibrate(spells[:4], 90)["recommande"] is None
    assert calibrate(spells, 90)["recommande"] == 85
    edge = calibrate([night(T0 + i * 24 * H, 74, 6) for i in range(5)], 90)
    assert edge["recommande"] == SEUILS[0] and not edge["fiable"]


# --- controller configuration ---


def test_threshold_per_zone():
    r = RisqueCfg(hr_humectation_zones={"z1": 85})
    assert r.seuil_humectation("z1") == 85 and r.seuil_humectation("z2") == 90
    with pytest.raises(ValidationError):
        RisqueCfg(hr_humectation_zones={"z1": 0.85})  # a fraction instead of %
    with pytest.raises(ValidationError, match="zones inconnues"):
        SerreCfg(
            config_version=0, zones=[{"id": "z1"}], risque={"hr_humectation_zones": {"z9": 85}}
        )


def test_rules_use_the_threshold_of_their_zone():
    """Same air at 87 %: a wet spell in z1 calibrated at 85 %, none in z2."""
    gh = greenhouse()
    risque = gh.cfg.risque.model_copy(update={"hr_humectation_zones": {"z1": 85}})
    gh.cfg = gh.cfg.model_copy(update={"risque": risque})
    state = GreenhouseState()
    wet = {}
    for zone in ("z1", "z2"):
        for i in range(13):
            feed(state, zone, "humidite", 87.0, T0 - (12 - i) * H)
            feed(state, zone, "temperature", 18.0, T0 - (12 - i) * H)
        wet[zone] = mildew_risk(ctx(gh, state, zone, T0))
    assert wet["z1"].humectation_h == pytest.approx(12) and wet["z1"].conditions
    assert wet["z2"].humectation_h == 0 and not wet["z2"].conditions


# --- API ---


@pytest.fixture
def api(tmp_path):
    return make_api(tmp_path, now=T0)


def observe(api, etat="mouillee", zone="z1", **kw):
    return api.client.post("/api/humectation", json={"zone": zone, "etat": etat, **kw})


def fill(api, n: int, seuil: float = 85):
    """n observed nights before T0, HR measured every 5 minutes."""
    with api.sessions.begin() as s:
        for i in range(n):
            ep, points = night(T0 - (n + 1 - i) * 24 * H, seuil, 6)
            for t, v in points:
                s.add(m.Mesure(ts=t, capteur_id="sht", zone="z1", type="humidite", noeud="esp32-01",
                               emplacement=None, valeur=v, unite="%", qualite="ok"))  # fmt: skip
            assert observe(api, ts=ep.debut.isoformat()).status_code == 201
            assert observe(api, "seche", ts=ep.fin.isoformat()).status_code == 201


def test_observations_are_recorded_listed_and_deleted(api):
    c = api.client
    r = observe(api, notes="gouttelettes en haut")
    assert r.status_code == 201 and r.json()["ts"] == T0.isoformat()
    assert r.json()["source"] == "utilisateur" and r.json()["conversation_id"] is None
    assert observe(api, source="agent").json()["source"] == "utilisateur"  # not for the API
    late = observe(api, "seche", "z2", il_y_a_min=60)  # on the clock of the greenhouse
    assert late.json()["ts"] == (T0 - H).isoformat()
    assert [o["zone"] for o in c.get("/api/humectation").json()] == ["z1", "z1", "z2"]
    assert len(c.get("/api/humectation", params={"zone": "z2"}).json()) == 1
    assert c.delete(f"/api/humectation/{r.json()['id']}").status_code == 204
    assert c.delete(f"/api/humectation/{r.json()['id']}").status_code == 404


def test_observation_refusals(api):
    assert observe(api, zone="z9").status_code == 404
    assert observe(api, "humide").status_code == 422
    assert observe(api, ts=(T0 + H).isoformat()).status_code == 422
    assert observe(api, ts=T0.isoformat(), il_y_a_min=5).status_code == 422  # one or the other
    assert observe(api, ts="2026-10-12T08:00:00").status_code == 422  # no time zone
    assert api.client.get("/api/humectation/calibration", params={"zone": "z9"}).status_code == 404


def test_calibration_then_threshold_in_the_exported_configuration(api):
    c = api.client
    fill(api, 4)
    r = c.get("/api/humectation/calibration", params={"zone": "z1"}).json()
    assert r["episodes_utilisables"] == 4 and r["recommande"] is None and r["actuel"] == 90
    refused = c.post("/api/humectation/appliquer", json={"zone": "z1"})
    assert refused.status_code == 422 and "il en faut 5" in refused.json()["detail"]

    with api.sessions.begin() as s:
        s.query(m.Humectation).delete()
        s.query(m.Mesure).delete()
    fill(api, 6)
    r = c.get("/api/humectation/calibration", params={"zone": "z1"}).json()
    assert r["recommande"] == 85 and r["fiable"] and len(r["liste"]) == 6
    assert "hr_humectation_zones: {z1: 85}" in report(r)

    done = c.post("/api/humectation/appliquer", json={"zone": "z1"})
    assert done.status_code == 200 and done.json()["actuel"] == 85
    with api.sessions() as s:
        out = build_config(s)
        cfg = SerreCfg.model_validate({"config_version": 1, **out})
        assert cfg.risque.seuil_humectation("z1") == 85 and cfg.risque.seuil_humectation("z2") == 90
        assert cfg.risque.hr_vision == 85 and cfg.securite.t_max == 35  # the rest is kept
    assert c.get("/api/humectation/calibration", params={"zone": "z1"}).json()["actuel"] == 85


def test_a_deleted_zone_does_not_block_the_publication(api):
    with api.sessions.begin() as s:
        serre = s.scalars(select(m.Serre)).one()
        risque = {**serre.parametres["risque"], "hr_humectation_zones": {"z1": 85, "z7": 88}}
        serre.parametres = {**serre.parametres, "risque": risque}
    with api.sessions() as s:
        assert build_config(s)["risque"]["hr_humectation_zones"] == {"z1": 85}
