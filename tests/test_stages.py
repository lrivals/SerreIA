"""Automatic growth stages: decision of the controller, day of the greenhouse (docs/22 L1)."""

from datetime import UTC, date, datetime, timedelta

import yaml

from backend.db import models as m
from edge.controller import stages
from edge.controller.config import ConfigWatcher, Greenhouse, SerreCfg
from edge.controller.persist import Store
from edge.controller.service import Controller

from .api_utils import make_api

SEMIS = date(2026, 7, 1)
JOUR = datetime(2026, 7, 12, 10, 0, tzinfo=UTC)  # 11 days: end of the nursery


def raw(stade="auto"):
    out = yaml.safe_load(open("edge/controller/serre.yaml"))
    out["zones"][1]["emplacements"][0]["plante"].update(stade=stade, date_semis=str(SEMIS))
    return out


def greenhouse(age: int, stade="auto") -> Greenhouse:
    cfg = SerreCfg.model_validate(raw(stade))
    return Greenhouse(cfg, cfg.load_recipes(), today=SEMIS + timedelta(days=age))


def stage_messages(out):
    return [x for _, x in out if getattr(getattr(x, "regle", None), "id", "") == stages.RULE_ID]


def test_stage_change_gives_one_decision_and_an_info_alert():
    ctl = Controller(greenhouse(10))
    assert stage_messages(ctl.tick(JOUR)) == []  # first sight: nothing changed
    assert ctl.stades == {"laitue-1": "pepiniere"}  # the tomato has a manual stage
    ctl.config = greenhouse(11)
    out = ctl.tick(JOUR + timedelta(seconds=10))
    (d,) = stage_messages(out)
    assert d.zone == "z2" and d.emplacements == ["z2-A1"] and d.ordres == []
    assert "11 jours depuis le semis, stade pepiniere → croissance" in d.explication
    assert "EC 0,25–0,5 → 0,5–1 mS/cm ; DLI cible aucun → 12 mol/m²" in d.explication
    assert d.preuves.consignes["ec"] == (0.5, 1.0)
    alerts = [x for t, x in out if t.endswith("/alerte") and "stade" in x.message]
    assert [a.niveau for a in alerts] == ["info"]
    assert stage_messages(ctl.tick(JOUR + timedelta(seconds=20))) == []  # once


def test_manual_stages_are_left_to_the_published_configuration():
    ctl = Controller(greenhouse(10, "croissance"))
    ctl.tick(JOUR)
    ctl.config = greenhouse(10, "finition")
    assert stage_messages(ctl.tick(JOUR + timedelta(seconds=10))) == []
    ctl.config = greenhouse(10)  # made automatic: followed from now on
    assert stage_messages(ctl.tick(JOUR + timedelta(seconds=20))) == []


def test_stage_changed_while_the_controller_was_stopped(tmp_path):
    ctl = Controller(greenhouse(10))
    ctl.tick(JOUR)
    assert Store(tmp_path).save(ctl, JOUR)
    new = Controller(greenhouse(11))
    assert Store(tmp_path).load(new, JOUR + timedelta(hours=1))
    assert len(stage_messages(new.tick(JOUR + timedelta(hours=1)))) == 1


def test_the_watcher_follows_the_clock_of_the_controller(tmp_path):
    path = tmp_path / "serre.yaml"
    path.write_text(yaml.safe_dump(raw(), allow_unicode=True))
    watcher = ConfigWatcher(path)
    # 21:59 UTC is still the same local day, 22:00 UTC is midnight in Paris.
    watcher.on_day(datetime(2026, 7, 11, 21, 59, tzinfo=UTC))
    assert watcher.get().stades["laitue-1"] == "pepiniere"
    assert watcher.get() is watcher.get()  # no reload while the day is the same
    watcher.on_day(datetime(2026, 7, 11, 22, 0, tzinfo=UTC))
    assert watcher.get().stades["laitue-1"] == "croissance"


def test_the_dashboard_uses_the_day_of_the_greenhouse(tmp_path):
    api = make_api(tmp_path)
    with api.sessions.begin() as s:
        p = s.get(m.Plante, "laitue-1")
        p.stade, p.date_semis = "auto", SEMIS

    def cible():
        return api.client.get("/api/consommation").json()["dli_cible"]["z2"]

    api.at(JOUR - timedelta(days=5))
    assert cible() is None  # nursery: no DLI target
    api.at(JOUR + timedelta(days=5))
    assert cible() == 12
