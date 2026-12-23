"""Forecast baselines (docs/22 L14): persistence, LightGBM features without look-ahead,
evaluation with a skill score, and the LightGBM runtime behind `load_forecaster`."""

import json

import numpy as np
import pandas as pd
import pytest

from edge.controller import forecast as F
from edge.controller import forecast_baselines as B
from edge.controller.state import GreenhouseState

from .controller_utils import NIGHT, ctx, feed, greenhouse, minutes


def daily(days=12, noise=0.0, seed=0, zone="z1"):
    """Temperature and HR on an exact 24 h cycle (+ noise), a fan switching at noon."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-07-01", periods=days * 144, freq="10min", tz="UTC")
    phase = (idx.hour.to_numpy() * 60 + idx.minute.to_numpy()) / 1440 * 2 * np.pi
    n = len(idx)
    return pd.DataFrame(
        {
            "ts": idx,
            "zone": zone,
            "temperature": 20 + 5 * np.sin(phase) + noise * rng.standard_normal(n),
            "humidite": 70 - 10 * np.sin(phase) + noise * rng.standard_normal(n),
            "t_ext": 15 + 5 * np.sin(phase),
            "etat_ventilo": (idx.hour.to_numpy() >= 12).astype(float),
        }
    )


def test_persistence_has_zero_skill_and_seasonal_is_exact_on_a_daily_cycle():
    res = B.evaluate(daily(), lgbm=False)
    for key in ("temperature +1h", "humidite +6h"):
        assert res[key]["persistance"]["skill"] == 0
    assert res["temperature +6h"]["persistance_24h"]["rmse"] == pytest.approx(0, abs=1e-6)
    assert res["temperature +6h"]["persistance"]["rmse"] > 1
    assert "ph +1h" not in res  # no pH in this zone: nothing to score
    assert "persistance" in B.markdown(res)


def test_features_use_the_past_only():
    grid = F.prepare(daily(days=2))
    before = B.lgbm_features(grid).iloc[100]
    grid.iloc[101:, grid.columns.get_loc("temperature")] = 99.0  # the future changes
    after = B.lgbm_features(grid).iloc[100]
    pd.testing.assert_series_equal(before, after)


def test_minutes_since_the_last_actuator_change():
    s = pd.Series([np.nan, 0, 0, 1, 1, 1, 0], dtype=float)
    out = B._minutes_since_change(s).tolist()
    assert np.isnan(out[0]) and out[1:] == [0, 10, 0, 10, 20, 0]


def test_lgbm_beats_persistence_at_6h():
    pytest.importorskip("lightgbm")
    res = B.evaluate(daily(days=14, noise=0.3))
    r = res["temperature +6h"]
    assert r["lgbm"]["skill"] > 0.5 and r["persistance"]["skill"] == 0


def test_lgbm_saved_model_runs_in_level2(tmp_path):
    pytest.importorskip("lightgbm")
    frames, _ = F._split(daily(days=6), 0.0)
    B.LGBMModel("lgbm-test", {"verbose": -1}).fit(frames).save(tmp_path)
    fc = F.load_forecaster(tmp_path)
    assert isinstance(fc, B.LGBMForecaster) and fc.name == "lgbm-test"
    gh, s = greenhouse(), GreenhouseState()
    for i in range(40):
        t = NIGHT - minutes(10 * (40 - i))
        feed(s, "z1", "temperature", 18.0 + 0.01 * i, t)
        feed(s, "z1", "humidite", 92.0, t)
    pred = fc.predict(F.history_frame(s.zone("z1"), NIGHT))
    assert {("temperature", "+1h"), ("humidite", "+6h"), ("humidite", "+10min")} <= set(pred)
    assert ("ph", "+1h") not in pred  # no pH measured in z1
    lvl = F.Level2(fc)
    lvl.evaluate(ctx(gh, s, "z1", NIGHT))  # the level 2 rules accept its predictions
    assert lvl.predictions["z1"][("humidite", "+6h")] == pred[("humidite", "+6h")]
    assert fc.predict(F.history_frame(GreenhouseState().zone("z1"), NIGHT)) is None


# --- campaign (docs/24 P4), no training: hand-made results and the baselines only --------


def _run(rmse: dict[str, float]) -> dict:
    ev = {}
    for key in ("temperature +1h", "temperature +6h", "humidite +1h", "humidite +6h"):
        p = rmse["persistance"]
        ev[key] = {m: {"rmse": v, "skill": 1 - v / p, "mae": v, "n": 10} for m, v in rmse.items()}
    return {"evaluation": ev}


def test_aggregate_and_verdict():
    good = {"persistance": 1.0, "persistance_24h": 1.2, "lgbm": 0.5, "gru": 0.4}
    bad = {**good, "gru": 0.6}
    runs = {"printemps": {g: _run(good if g < 4 else bad) for g in range(5)}}
    agg = B.aggregate(runs)
    row = agg["printemps"]["temperature +1h"]
    assert row["graines"] == 5 and row["gru_bat_lgbm"] == 4 and row["lgbm_bat_persistance"] == 5
    assert row["lgbm"]["rmse"] == (0.5, 0.0)
    assert row["skill_gru_lgbm"][0] == pytest.approx((4 * 0.2 - 0.2) / 5)
    v = B.verdict(agg)
    assert v["gru_retenu"] and v["hypothese_lgbm"] and not v["arret"]
    runs["ete"] = {g: _run(good if g < 3 else bad) for g in range(5)}  # 3/5 only
    v = B.verdict(B.aggregate(runs))
    assert not v["gru_retenu"] and "LightGBM reste" in v["texte"]
    flip = {**good, "lgbm": 1.5}  # LightGBM worse than persistence on one seed
    runs["ete"][0] = _run(flip)
    v = B.verdict(B.aggregate(runs))
    assert v["arret"] and v["texte"].startswith("Arrêt")
    md = B.markdown_campaign(B.aggregate(runs), v)
    assert "± " in md and "**Verdict**" in md and "4/5" in md


def test_campaign_without_gru_resumes(tmp_path):
    pytest.importorskip("lightgbm")
    calls = []

    def generate(days, seed, saison):
        calls.append((saison, seed))
        return pd.concat([daily(days, noise=0.3, seed=seed, zone=z) for z in ("z1", "z2")])

    res = B.campaign([0, 1], ["printemps"], 14, tmp_path, gru=False, generate=generate)
    assert (tmp_path / "rapport.md").exists() and (tmp_path / "resultats.json").exists()
    assert res["verdict"]["texte"].startswith(("Incomplet", "Arrêt"))  # no GRU
    row = res["agregat"]["printemps"]["temperature +6h"]
    assert row["graines"] == 2 and "lgbm" in row and "gru" not in row
    run = json.loads((tmp_path / "printemps_graine0" / "resultat.json").read_text())
    assert "z1 temperature" in run["derive"] and 0 <= run["derive"]["z1 temperature"]["ks"] <= 1
    B.campaign([0, 1], ["printemps"], 14, tmp_path, gru=False, generate=generate)
    assert len(calls) == 2  # second call: every run read back from its JSON
