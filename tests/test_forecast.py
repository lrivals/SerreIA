"""Level 2 forecast (docs/06 §4): windowing, ONNX export / runtime of an untrained GRU, and
the rules on top of it with a stub forecaster. No training here."""

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from edge.controller import forecast as F
from edge.controller.state import GreenhouseState

from .controller_utils import NIGHT, NOON, ctx, feed, greenhouse, minutes


def synthetic(hours=40, zone=None):
    idx = pd.date_range("2026-07-01", periods=hours * 6, freq="10min", tz="UTC")
    h = idx.hour.to_numpy()
    df = pd.DataFrame(
        {
            "ts": idx,
            "temperature": 20 + 5 * np.sin(h / 24 * 2 * np.pi),
            "humidite": 70.0,
            "pression": np.linspace(1010, 1000, len(idx)),
            "etat_ventilo": (h > 12).astype(float),
        }
    )
    if zone:
        df["zone"] = zone
    return df


def test_prepare_grid_and_derived_features():
    frame = F.prepare(synthetic())
    assert list(frame.columns) == F.FEATURES and len(frame) == 240
    assert frame["ph"].isna().all()  # missing columns exist, as NaN
    assert frame["pression_tendance_3h"].iloc[-1] == pytest.approx(-10 / 239 * 18, rel=1e-3)
    assert frame["h_sin"].between(-1, 1).all()


def test_make_windows_shapes_and_masks():
    x = np.arange(300 * 2, dtype=np.float32).reshape(300, 2)
    y = np.stack([np.arange(300, dtype=np.float32), np.full(300, np.nan, np.float32)], 1)
    X, Y = F.make_windows(x, y, window=10, horizons=(1, 5))
    assert X.shape == (300 - 10 - 5 + 1, 10, 2) and Y.shape == (X.shape[0], 4)
    assert X[0, -1, 0] == 18 and Y[0, 0] == 10 and Y[0, 2] == 14  # last row 9, +1 and +5 steps
    assert np.isnan(Y[:, 1]).all()  # missing target kept (masked in the loss)
    X, Y = F.make_windows(x, np.full((300, 2), np.nan, np.float32), window=10, horizons=(1,))
    assert len(X) == 0


def test_split_per_zone():
    df = pd.concat([synthetic(40, "z1"), synthetic(40, "z2")])
    frames, cuts = F._split(df, 0.25)
    assert len(frames) == 2 and cuts == [180, 180]


def test_onnx_export_and_runtime(tmp_path):
    pytest.importorskip("torch")
    pytest.importorskip("onnxruntime")
    norm = F.Norm.fit(F.prepare(synthetic()))
    model = F.build_model(hidden=8, layers=1)  # untrained
    F.export_onnx(model, tmp_path, norm, "gru-test")
    fc = F.Forecaster(tmp_path)
    assert fc.name == "gru-test"
    s = GreenhouseState()
    for i in range(F.WINDOW + 20):
        t = NOON - minutes(10 * (F.WINDOW + 20 - i))
        feed(s, "z1", "temperature", 20.0, t)
        feed(s, "z1", "humidite", 70.0, t)
    pred = fc.predict(F.history_frame(s.zone("z1"), NOON))
    assert set(pred) == set(F.OUTPUTS) and all(np.isfinite(v) for v in pred.values())
    assert fc.predict(F.history_frame(GreenhouseState().zone("z1"), NOON)) is None
    assert F.load_forecaster(tmp_path / "absent") is None


class Stub:
    name = "stub"

    def __init__(self, hr6=90.0, t1=20.0):
        self.hr6, self.t1 = hr6, t1

    def predict(self, frame):
        return {
            (t, h): (
                self.hr6
                if (t, h) == ("humidite", "+6h")
                else self.t1
                if t == "temperature"
                else 1.0
            )
            for t, h in F.OUTPUTS
        }


def test_preventive_ventilation_at_night():
    gh, s = greenhouse(), GreenhouseState()
    feed(s, "z1", "humidite", 80, NIGHT)
    lvl = F.Level2(Stub(hr6=90))
    p = [p for p in lvl.evaluate(ctx(gh, s, "z1", NIGHT)) if p.orders]
    assert p and p[0].niveau == 2 and p[0].preuves.prevision[0].horizon == "+6h"
    assert p[0].orders[0].duree_s == 900
    assert not [p for p in F.Level2(Stub(hr6=90)).evaluate(ctx(gh, s, "z1", NOON)) if p.orders]
    assert not [p for p in F.Level2(Stub(hr6=80)).evaluate(ctx(gh, s, "z1", NIGHT)) if p.orders]
    assert F.Level2(None).evaluate(ctx(gh, s, "z1", NIGHT)) == []


def test_sensor_anomaly_against_forecast():
    gh, s = greenhouse(), GreenhouseState()
    lvl = F.Level2(Stub(hr6=50, t1=20.0), period=timedelta(minutes=10), min_residuals=5)
    t, alerts = NOON, []
    for i in range(30):
        feed(s, "z1", "temperature", 20.0 + 0.1 * (i % 2) if i < 25 else 30.0, t)
        alerts += [p for p in lvl.evaluate(ctx(gh, s, "z1", t)) if p.alerte]
        t += minutes(10)
    assert alerts and "suspect" in alerts[0].alerte.message
    assert alerts[0].regle.id == "prevision.anomalie_capteur"


def wet_zone(s, hours, hr=93.0, t=17.0):
    start = NIGHT - timedelta(hours=hours)
    for i in range(int(hours * 6) + 1):
        ts = start + minutes(10 * i)
        feed(s, "z1", "humidite", hr, ts)
        feed(s, "z1", "temperature", t, ts)


def preavis(lvl, gh, s, now=NIGHT):
    return [
        p for p in lvl.evaluate(ctx(gh, s, "z1", now)) if p.regle.id == "prevision.maladie.preavis"
    ]


def test_mildew_early_warning_from_the_forecast():
    gh, s = greenhouse(), GreenhouseState()
    wet_zone(s, 6)  # wet for 6 h: tomato needs 10 h (unsourced default)
    (p,) = preavis(F.Level2(Stub(hr6=95, t1=18.0)), gh, s)
    assert p.niveau == 2 and not p.orders and p.alerte.niveau == "warning"
    assert "infection attendue vers 07:00" in p.explication  # 6 h ago + 10 h, local time
    assert {e.grandeur for e in p.preuves.prevision} == {"humidite", "temperature"}
    assert preavis(F.Level2(Stub(hr6=80, t1=18.0)), gh, s) == []  # dries out
    infected = GreenhouseState()
    wet_zone(infected, 11)  # infection already declared: the level 1 rule speaks
    assert preavis(F.Level2(Stub(hr6=95, t1=18.0)), gh, infected) == []
    dry = GreenhouseState()
    wet_zone(dry, 6, hr=80)
    assert preavis(F.Level2(Stub(hr6=95, t1=18.0)), gh, dry) == []


# --- leak-free protocol (docs/24 P4) ------------------------------------------------------


def test_chrono_blocks_gap_before_each_block():
    b = F.chrono_blocks(8640)  # 60 days at 10 min
    assert (b.train.start, b.train.stop) == (0, 5184)
    assert (b.selection.start, b.selection.stop) == (5184 + F.GAP, 6912)
    assert (b.test.start, b.test.stop) == (6912 + F.GAP, 8640)
    old = F.chrono_blocks(1000, sel_frac=0.2, test_frac=0.0, gap=0)  # no test block
    assert old.test.start == old.test.stop == 1000 and old.selection == slice(800, 1000)


def test_no_test_window_touches_training():
    """Every row a test (or selection) window reads, inputs and targets, lies at least the
    24 h gap after the last row any training window reads, for the GRU windows and for the
    rows the baselines are scored on."""
    from edge.controller import forecast_baselines as B

    df = pd.concat([synthetic(24 * 30, "z1"), synthetic(24 * 30, "z2")])
    frames, blocks = F.split_blocks(df)
    norm = F.Norm.fit(pd.concat([f.iloc[b.train] for f, b in zip(frames, blocks, strict=True)]))
    h_max = max(F.HORIZONS.values())
    spans = {}
    for which in ("train", "selection", "test"):
        _, _, idx = F.block_windows(frames, blocks, which, norm, return_index=True)
        assert idx, which
        for z, i in idx:
            first, last = i - F.WINDOW, i - 1 + h_max  # inputs [i - W, i), last target
            lo, hi = spans.get((which, z), (first, last))
            spans[(which, z)] = (min(lo, first), max(hi, last))
    for z, b in enumerate(blocks):
        train_last = spans[("train", z)][1]
        assert train_last < b.train.stop
        assert spans[("selection", z)][0] - train_last > F.GAP
        assert spans[("test", z)][0] - spans[("selection", z)][1] > F.GAP
        assert spans[("test", z)][1] < b.test.stop
        # baselines: scored rows read at most 24 h back (persistence 24 h, LightGBM lags)
        rows = np.flatnonzero(B.scored_rows(len(frames[z]), b.test))
        assert rows.min() - B.SEASON + 1 >= b.test.start
        assert rows.min() - b.selection.stop >= F.GAP + F.WINDOW - 1


def test_normalisation_fitted_on_the_train_block_only():
    df = synthetic(24 * 30, "z1")
    df.loc[df.index[-500:], "temperature"] = 100.0  # the test block only
    frames, blocks = F.split_blocks(df)
    norm = F.Norm.fit(frames[0].iloc[blocks[0].train])
    assert norm.mean["temperature"] < 30


def test_simulator_seasonal_start():
    from sim.dataset import SEASONS, generate

    df = generate(days=0.05, seed=1, saison="ete")
    assert df["ts"].min().date() == SEASONS["ete"].date()
    with pytest.raises(ValueError):
        generate(days=0.05, saison="hiver")
    with pytest.raises(ValueError):
        generate(days=0.05, start=SEASONS["ete"], saison="ete")
