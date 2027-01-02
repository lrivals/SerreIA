"""Level 2, forecasting with a recurrent network (docs/06 §4).

    python -m edge.controller.forecast train --donnees historique.parquet --out edge/models/forecast
    python -m edge.controller.forecast train --sim-jours 60   # mechanics check (simulator)
    python -m edge.controller.forecast train --modele lgbm --sim-jours 60   # no torch
    python -m edge.controller.forecast evaluate --sim-jours 60 [--gru edge/models/forecast]
    python -m edge.controller.forecast campagne --graines 0 1 2 3 4   # banc P4 (docs/24)

- Inputs, a 24 h window at a 10 min step: sensors (with the 3 h pressure trend of the
  BMP280), actuator states, outside temperature (`temperature_ext` probe, simulator), hour
  and season (sin / cos), vision outputs (anomaly score, green area).
- Outputs: T, HR, pH and EC at +1 h and +6 h.
- Model: GRU (Temporal Fusion Transformer later if the data allow it), trained with torch
  (`vision` extra) and exported to ONNX; the Pi runs it with onnxruntime, like edge/vision.
- Usage: anticipation (`prevision.humidite.ventilation_preventive`: HR forecast > 85 % at
  night → preventive ventilation against mildew) and sensor anomaly detection (measure far
  from the +1 h forecast made one hour earlier, beyond k sigma of the past residuals).

Baselines (docs/22 L14, `forecast_baselines.py`): persistence, 24 h persistence and
LightGBM, scored with `evaluate` on a chronological test block (skill score against the
persistence). The GRU is only deployed if it beats LightGBM there; a LightGBM model saved in
the model directory (`meta.json` `"type": "lgbm"`) is loaded instead of the ONNX GRU.

Leak-free protocol (docs/24 P4): per zone, chronological blocks train 60 % / selection 20 %
/ test 20 % with a `GAP` of 24 h (one input window) before each block. Every window of a
block lies inside it (inputs and targets), the normalisation is fitted on the train block,
the best epoch is chosen on the selection block and the error is reported on the test block,
never used to choose anything. `campagne` repeats it over seeds and seasons.

Training data: a wide table (`ts` column + feature columns, missing ones allowed), exported
from TimescaleDB or produced by `sim.dataset`. Until weeks of real data exist, train on the
simulator to validate the mechanics only.
"""

import argparse
import json
import logging
import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from common import journaux
from common.mqtt import Actuator, PreuvePrevision, Preuves, SensorType

from .context import Ctx
from .decisions import AlertSpec, Order, Proposal, evidence, fmt, rule
from .state import GreenhouseState, Series, ZoneState
from .vision_alerts import abnormal_score

log = logging.getLogger(__name__)

STEP = timedelta(minutes=10)
WINDOW = 144  # 24 h
HORIZONS = {"+1h": 6, "+6h": 36}  # in steps
SENSORS = [
    "temperature",
    "humidite",
    "pression",
    "lux",
    "co2",
    "ph",
    "ec",
    "temp_eau",
    "humidite_sol",
]
ACTUATORS = [f"etat_{a.value}" for a in Actuator]
EXTRA = ["t_ext", "vision_anomalie", "surface_verte"]
DERIVED = ["pression_tendance_3h", "h_sin", "h_cos", "j_sin", "j_cos"]
FEATURES = SENSORS + ACTUATORS + EXTRA + DERIVED
TARGETS = ["temperature", "humidite", "ph", "ec"]
OUTPUTS = [(t, h) for h in HORIZONS for t in TARGETS]  # model output order
MIN_SIGMA = {"temperature": 0.3, "humidite": 2.0, "ph": 0.05, "ec": 0.05}
MODEL_FILE, META_FILE = "forecast.onnx", "meta.json"
GAP = WINDOW  # rows dropped before the selection and test blocks (24 h)
SEL_FRAC, TEST_FRAC = 0.2, 0.2


# --- data -------------------------------------------------------------------------------


def prepare(df):
    """Wide frame (DatetimeIndex or `ts` column) -> regular 10 min grid with every FEATURE."""
    import pandas as pd

    if "ts" in df.columns:
        df = df.set_index(pd.to_datetime(df["ts"], utc=True)).drop(columns="ts")
    df = df.sort_index()
    cols = [c for c in SENSORS + ACTUATORS + EXTRA if c in df.columns]
    out = df[cols].astype(float).resample(STEP).mean()
    out = out.reindex(columns=SENSORS + ACTUATORS + EXTRA)
    out[SENSORS + EXTRA] = out[SENSORS + EXTRA].ffill(limit=6)  # 1 h gap at most
    out[ACTUATORS] = out[ACTUATORS].ffill()  # a state holds until the next change
    out["pression_tendance_3h"] = out["pression"] - out["pression"].shift(18)
    idx = out.index
    hour = (idx.hour + idx.minute / 60) / 24 * 2 * math.pi
    day = idx.dayofyear / 365.25 * 2 * math.pi
    out["h_sin"], out["h_cos"] = np.sin(hour), np.cos(hour)
    out["j_sin"], out["j_cos"] = np.sin(day), np.cos(day)
    return out[FEATURES]


@dataclass
class Norm:
    mean: dict[str, float]
    std: dict[str, float]

    @classmethod
    def fit(cls, frame) -> "Norm":
        mean = frame.mean().fillna(0.0)
        std = frame.std().fillna(1.0).replace(0.0, 1.0)
        return cls(mean.to_dict(), std.to_dict())

    def apply(self, frame, cols: list[str]) -> np.ndarray:
        """Normalised float32 array; missing values -> 0 (the mean)."""
        m = np.array([self.mean[c] for c in cols], np.float32)
        s = np.array([self.std[c] for c in cols], np.float32)
        x = (frame[cols].to_numpy(np.float32) - m) / s
        return np.nan_to_num(x, nan=0.0)


def make_windows(
    x: np.ndarray,
    y: np.ndarray,
    window: int = WINDOW,
    horizons: tuple[int, ...] = tuple(HORIZONS.values()),
    return_index: bool = False,
):
    """x (T, F), y (T, n_targets) with NaN for missing targets ->
    X (N, window, F), Y (N, n_targets * n_horizons) in OUTPUTS order, NaN kept (masked in
    the loss: a soil zone has no pH / EC). Windows without any target are dropped. The
    window ends at i - 1, targets at i - 1 + h. `return_index`: also the i of each window
    (its inputs are the rows [i - window, i), its last target the row i - 1 + max(h))."""
    xs, ys, ends = [], [], []
    for i in range(window, len(x) - max(horizons) + 1):
        target = np.concatenate([y[i - 1 + h] for h in horizons])
        if np.isnan(target).all():
            continue
        xs.append(x[i - window : i])
        ys.append(target)
        ends.append(i)
    if not xs:
        n_out = y.shape[1] * len(horizons)
        out = np.zeros((0, window, x.shape[1]), np.float32), np.zeros((0, n_out), np.float32)
    else:
        out = np.stack(xs).astype(np.float32), np.stack(ys).astype(np.float32)
    return (*out, np.array(ends, int)) if return_index else out


def targets_array(frame, norm: Norm) -> np.ndarray:
    """Normalised targets, NaN kept (dropped by make_windows)."""
    m = np.array([norm.mean[c] for c in TARGETS], np.float32)
    s = np.array([norm.std[c] for c in TARGETS], np.float32)
    return (frame[TARGETS].to_numpy(np.float32) - m) / s


# --- model (torch, training only) -------------------------------------------------------


def build_model(
    n_features: int = len(FEATURES),
    n_outputs: int = len(OUTPUTS),
    hidden: int = 64,
    layers: int = 2,
    dropout: float = 0.1,
):
    import torch
    from torch import nn

    class GRUForecaster(nn.Module):
        def __init__(self):
            super().__init__()
            self.gru = nn.GRU(
                n_features, hidden, layers, batch_first=True, dropout=dropout if layers > 1 else 0.0
            )
            self.head = nn.Sequential(
                nn.Linear(hidden, hidden), nn.ReLU(), nn.Linear(hidden, n_outputs)
            )

        def forward(self, x: "torch.Tensor") -> "torch.Tensor":
            out, _ = self.gru(x)
            return self.head(out[:, -1])

    return GRUForecaster()


def export_onnx(model, out_dir: Path, norm: Norm, name: str, window: int = WINDOW) -> Path:
    """Write forecast.onnx + meta.json (features, targets, horizons, normalisation)."""
    import torch

    out_dir.mkdir(parents=True, exist_ok=True)
    model.eval()
    n_features = model.gru.input_size
    torch.onnx.export(
        model,
        torch.zeros(1, window, n_features),
        out_dir / MODEL_FILE,
        input_names=["x"],
        output_names=["y"],  # batch 1: one window per prediction
        opset_version=17,
        dynamo=False,
    )
    meta = {
        "modele": name,
        "features": FEATURES,
        "outputs": [list(o) for o in OUTPUTS],
        "horizons": HORIZONS,
        "step_s": STEP.total_seconds(),
        "window": window,
        "mean": norm.mean,
        "std": norm.std,
    }
    (out_dir / META_FILE).write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return out_dir / MODEL_FILE


def _frames(df) -> list:
    """Per zone (column `zone`, optional): regular grids."""
    groups = (
        [g.drop(columns="zone") for _, g in df.groupby("zone")] if "zone" in df.columns else [df]
    )
    return [prepare(g) for g in groups]


def _split(df, val_frac: float):
    """Regular grids per zone and a single chronological cut (no gap: the LightGBM model
    of `train --modele lgbm` uses the whole history, `val_frac` = 0)."""
    frames = _frames(df)
    cuts = [int(len(f) * (1 - val_frac)) for f in frames]
    return frames, cuts


@dataclass(frozen=True)
class Blocks:
    """Row ranges of one zone: train, selection (best epoch), test (reported only)."""

    train: slice
    selection: slice
    test: slice


def chrono_blocks(
    n: int, sel_frac: float = SEL_FRAC, test_frac: float = TEST_FRAC, gap: int = GAP
) -> Blocks:
    """Chronological train / selection / test blocks of n rows, `gap` rows dropped before the
    selection and the test blocks. An empty fraction gives an empty block (and no gap)."""
    a = int(round(n * (1 - sel_frac - test_frac)))
    b = int(round(n * (1 - test_frac)))
    sel = slice(min(a + gap, b), b) if sel_frac > 0 else slice(b, b)
    test = slice(min(b + gap, n), n) if test_frac > 0 else slice(n, n)
    return Blocks(slice(0, a), sel, test)


def split_blocks(
    df, sel_frac: float = SEL_FRAC, test_frac: float = TEST_FRAC, gap: int = GAP
) -> tuple[list, list[Blocks]]:
    """Regular grids per zone and their `chrono_blocks`."""
    frames = _frames(df)
    return frames, [chrono_blocks(len(f), sel_frac, test_frac, gap) for f in frames]


def block_windows(frames, blocks, which: str, norm: "Norm", return_index: bool = False):
    """Windows of one block (`train`, `selection`, `test`) of every zone, concatenated: each
    window lies inside its block. `return_index`: also (zone, global i) of each window."""
    xs, ys, idx = [], [], []
    for z, (f, blk) in enumerate(zip(frames, blocks, strict=True)):
        s = getattr(blk, which)
        x, y = norm.apply(f, FEATURES)[s], targets_array(f, norm)[s]
        xw, yw, ends = make_windows(x, y, return_index=True)
        xs.append(xw)
        ys.append(yw)
        idx += [(z, s.start + i) for i in ends]
    out = np.concatenate(xs), np.concatenate(ys)
    return (*out, idx) if return_index else out


def train(
    df,
    out_dir: Path,
    name: str = "gru-v1",
    epochs: int = 30,
    hidden: int = 64,
    layers: int = 2,
    lr: float = 1e-3,
    batch: int = 128,
    sel_frac: float = SEL_FRAC,
    test_frac: float = TEST_FRAC,
    gap: int = GAP,
    device: str = "cpu",
    seed: int | None = None,
) -> dict:
    """GRU on the train block, best epoch on the masked MAE of the selection block, exported
    to ONNX. Returns the MAE per (target, horizon) in physical units on the selection block
    and, if `test_frac` > 0, on the test block (`{"selection": …, "test": …, "epoque": n}`)."""
    import pandas as pd
    import torch

    if seed is not None:
        torch.manual_seed(seed)
    frames, blocks = split_blocks(df, sel_frac, test_frac, gap)
    norm = Norm.fit(pd.concat([f.iloc[b.train] for f, b in zip(frames, blocks, strict=True)]))
    xtr, ytr = block_windows(frames, blocks, "train", norm)
    xva, yva = block_windows(frames, blocks, "selection", norm)
    if len(xtr) == 0 or len(xva) == 0:
        raise ValueError(f"historique trop court : {sum(len(f) for f in frames)} pas de 10 min")
    log.info("fenêtres : %d entraînement, %d sélection", len(xtr), len(xva))

    model = build_model(len(FEATURES), len(OUTPUTS), hidden, layers).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)

    def masked(pred, target):
        mask = ~torch.isnan(target)
        err = torch.nn.functional.smooth_l1_loss(pred[mask], target[mask], reduction="mean")
        return err

    xtr_t, ytr_t = torch.from_numpy(xtr), torch.from_numpy(ytr)
    xva_t, yva_t = torch.from_numpy(xva).to(device), torch.from_numpy(yva).to(device)
    best, best_state, best_epoch = float("inf"), None, 0
    for epoch in range(epochs):
        model.train()
        perm = torch.randperm(len(xtr_t))
        for i in range(0, len(perm), batch):
            j = perm[i : i + batch]
            opt.zero_grad()
            loss = masked(model(xtr_t[j].to(device)), ytr_t[j].to(device))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
        model.eval()
        with torch.no_grad():
            d = model(xva_t) - yva_t
            val = d[~torch.isnan(d)].abs().mean().item()
        log.info("époque %d : MAE sélection (normalisée) %.4f", epoch + 1, val)
        if val < best:
            best, best_epoch = val, epoch + 1
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_state)
    model.cpu().eval()
    std = np.array([norm.std[t] for t, _ in OUTPUTS], np.float32)

    def mae(x, y) -> dict[str, float]:
        with torch.no_grad():
            pred = model(torch.from_numpy(x)).numpy()
        errors = np.nanmean(np.abs(pred - y), axis=0) * std
        return {f"{t} {h}": float(v) for (t, h), v in zip(OUTPUTS, errors, strict=True)}

    res = {"selection": mae(xva, yva), "epoque": best_epoch}
    xte, yte = block_windows(frames, blocks, "test", norm)
    if len(xte):
        res["test"] = mae(xte, yte)
    export_onnx(model, out_dir, norm, name)
    (out_dir / "metriques.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    return res


# --- runtime (onnxruntime, Pi) ------------------------------------------------------------


def outdoor_history(state: GreenhouseState) -> Series | None:
    """History of the outdoor probe: one serves every zone, whatever the zone of its node
    (the one that spoke last if there are several); None without a probe."""
    s = SensorType.TEMPERATURE_EXT
    return max(
        (h for zs in state.zones.values() if (h := zs.history.get(s))),
        key=lambda h: h[-1][0],
        default=None,
    )


def history_frame(zs: ZoneState, now: datetime, dehors: Iterable | None = None):
    """Wide frame of the last 24 h of a zone, from the controller state; `dehors`: the
    (instant, °C) of the outdoor probe (`outdoor_history`), the `t_ext` of the model."""
    import pandas as pd

    start = now - STEP * (WINDOW + 18)  # + the pressure trend lag
    cols = {}
    for name, hist in zs.history.items():
        if name in SENSORS or name in ACTUATORS:
            pts = [(t, v) for t, v in hist if t >= start]
            if name in ACTUATORS and not pts and name.removeprefix("etat_") in zs.actuators:
                pts = [(start, zs.actuator_level(name.removeprefix("etat_")))]  # held state
            if pts:
                cols[name] = pd.Series(
                    [v for _, v in pts], index=pd.DatetimeIndex([t for t, _ in pts])
                )
    ext = [(t, v) for t, v in dehors or () if t >= start]
    if ext:
        cols["t_ext"] = pd.Series([v for _, v in ext], index=pd.DatetimeIndex([t for t, _ in ext]))
    vis = [(r.ts, abnormal_score(r), r.surface_verte_px) for r in zs.vision if r.ts >= start]
    if vis:
        idx = pd.DatetimeIndex([t for t, _, _ in vis])
        cols["vision_anomalie"] = pd.Series([a for _, a, _ in vis], index=idx)
        cols["surface_verte"] = pd.Series([float(s) for _, _, s in vis], index=idx)
    frame = pd.DataFrame(cols)
    grid = pd.date_range(start, now, freq=STEP, tz="UTC")
    frame = pd.concat([frame, pd.DataFrame(index=grid)]).sort_index()
    return frame[~frame.index.duplicated()]


class Forecaster:
    """ONNX model + meta.json written by `export_onnx`."""

    def __init__(self, model_dir: Path):
        import onnxruntime as ort

        self.meta = json.loads((model_dir / META_FILE).read_text())
        self.name = self.meta["modele"]
        self.window = self.meta["window"]
        self.outputs = [tuple(o) for o in self.meta["outputs"]]
        self.norm = Norm(self.meta["mean"], self.meta["std"])
        self.session = ort.InferenceSession(
            str(model_dir / MODEL_FILE), providers=["CPUExecutionProvider"]
        )

    def predict(self, frame) -> dict[tuple[str, str], float] | None:
        """Forecast from a wide history frame; None if less than a full window of data."""
        grid = prepare(frame)
        if len(grid) < self.window or grid[SENSORS].iloc[-self.window :].notna().sum().sum() == 0:
            return None
        x = self.norm.apply(grid.iloc[-self.window :], self.meta["features"])[None]
        y = self.session.run(None, {"x": x})[0][0]
        return {
            (t, h): float(v * self.norm.std[t] + self.norm.mean[t])
            for (t, h), v in zip(self.outputs, y, strict=True)
        }


def load_forecaster(path: Path | None):
    """ONNX GRU (`Forecaster`) or LightGBM (`LGBMForecaster`), from `meta.json["type"]`."""
    if path is not None and (path / META_FILE).exists():
        kind = json.loads((path / META_FILE).read_text()).get("type", "gru")
        if kind == "lgbm":
            from .forecast_baselines import LGBMForecaster

            return LGBMForecaster(path)
    if path is None or not (path / MODEL_FILE).exists():
        log.info("pas de modèle de prévision (%s) : niveau 2 désactivé", path)
        return None
    return Forecaster(path)


# --- level 2 rules ------------------------------------------------------------------------


@dataclass
class Residuals:
    """EWMA of the squared +1 h forecast errors of one quantity."""

    floor: float
    alpha: float = 0.02
    var: float | None = None
    n: int = 0

    @property
    def sigma(self) -> float:
        return max(self.floor, math.sqrt(self.var or 0.0))

    def update(self, r: float) -> None:
        self.var = r * r if self.var is None else (1 - self.alpha) * self.var + self.alpha * r * r
        self.n += 1


@dataclass
class Level2:
    forecaster: Forecaster | None
    period: timedelta = STEP
    min_residuals: int = 20
    last: dict[str, datetime] = field(default_factory=dict)
    predictions: dict[str, dict[tuple[str, str], float]] = field(default_factory=dict)
    due: dict[str, deque] = field(default_factory=dict)  # zone -> (due ts, grandeur, value)
    residuals: dict[tuple[str, str], Residuals] = field(default_factory=dict)
    dehors: Series | None = None  # `outdoor_history`, set by the controller at every tick

    def evaluate(self, ctx: Ctx) -> list[Proposal]:
        if self.forecaster is None:
            return []
        out = self._anomalies(ctx)
        last = self.last.get(ctx.zone)
        if last is None or ctx.now - last >= self.period:
            self.last[ctx.zone] = ctx.now
            pred = self.forecaster.predict(history_frame(ctx.zs, ctx.now, self.dehors))
            if pred is not None:
                self.predictions[ctx.zone] = pred
                q = self.due.setdefault(ctx.zone, deque())
                for t in TARGETS:  # a LightGBM model omits the targets the zone lacks
                    if (t, "+1h") in pred:
                        q.append((ctx.now + STEP * HORIZONS["+1h"], t, pred[(t, "+1h")]))
        return out + self._preventive(ctx) + self._preavis(ctx)

    def _anomalies(self, ctx: Ctx) -> list[Proposal]:
        out, q, k = [], self.due.get(ctx.zone, deque()), ctx.gh.cfg.prevision.ecart_sigma
        while q and q[0][0] <= ctx.now:
            _, grandeur, predicted = q.popleft()
            measured = ctx.value(grandeur)
            if measured is None:
                continue
            res = self.residuals.setdefault((ctx.zone, grandeur), Residuals(MIN_SIGMA[grandeur]))
            r = measured - predicted
            if res.n >= self.min_residuals and abs(r) > k * res.sigma:
                reading = ctx.reading(grandeur)
                msg = (
                    f"{grandeur} mesurée {fmt(measured, 2)} loin de la prévision "
                    f"{fmt(predicted, 2)} "
                    f"(écart {fmt(abs(r) / res.sigma)} σ) : capteur {reading.noeud} suspect ?"
                )
                out.append(
                    Proposal(
                        zone=ctx.zone,
                        regle=rule("prevision.anomalie_capteur"),
                        niveau=2,
                        type="exceptionnelle",
                        explication=msg,
                        alerte=AlertSpec(
                            "warning",
                            f"{ctx.zone} : {msg}",
                            f"{ctx.zone}/prevision.anomalie/{grandeur}",
                        ),
                        preuves=Preuves(
                            capteurs=[evidence(ctx.zone, grandeur, reading)],
                            prevision=[
                                PreuvePrevision(
                                    grandeur=grandeur,
                                    horizon="+1h",
                                    valeur=round(predicted, 3),
                                    modele=self.forecaster.name,
                                )
                            ],
                        ),
                    )
                )
            else:
                res.update(r)
        return out

    def _preavis(self, ctx: Ctx) -> list[Proposal]:
        """`prevision.maladie.preavis` (docs/22 L5): the zone is wet now and the forecast
        keeps it wet at +6 h → the mildew infection criterion is run on the projected
        wetness (current spell + 6 h, assumed continuous: only the +6 h point is known) at
        the mean of the current and forecast T°. Alert only, before the infection."""
        from .risk import mildew_risk

        pred, cfg = self.predictions.get(ctx.zone), ctx.gh.cfg.risque
        if pred is None:
            return []
        hr6, t6 = pred.get(("humidite", "+6h")), pred.get(("temperature", "+6h"))
        hr = ctx.value(SensorType.HUMIDITE)
        seuil = cfg.seuil_humectation(ctx.zone)
        if None in (hr6, t6, hr) or hr <= seuil or hr6 <= seuil:
            return []
        risk = mildew_risk(ctx)
        t_now = risk.t_humectation
        if t_now is None:
            t_now = ctx.value(SensorType.TEMPERATURE)
        if risk.conditions or t_now is None:
            return []
        lwd, t_proj = risk.humectation_h + 6, (t_now + t6) / 2
        start = ctx.now - timedelta(hours=risk.humectation_h)
        at = {}
        for s in risk.especes:
            if s.params.infected(lwd, t_proj):
                dh = s.params.degres_heures_min
                need = max(s.params.lwd_min_h, dh / t_proj if dh and t_proj > 0 else 0.0)
                at[s.espece] = max(ctx.now, start + timedelta(hours=need))
        if not at:
            return []
        when = min(at.values()).astimezone(ctx.local.tzinfo)
        msg = (
            f"HR {fmt(hr)} % depuis {fmt(risk.humectation_h)} h, prévue {fmt(hr6)} % à +6 h "
            f"→ préavis mildiou ({', '.join(sorted(at))}) : infection attendue vers "
            f"{when:%H:%M} si l'humidité se maintient"
        )
        rid = "prevision.maladie.preavis"
        return [
            Proposal(
                zone=ctx.zone,
                regle=rule(rid),
                niveau=2,
                type="exceptionnelle",
                explication=msg,
                alerte=AlertSpec(
                    "warning",
                    f"{ctx.zone} : {msg}",
                    f"{ctx.zone}/{rid}",
                    f"{ctx.zone} : préavis mildiou levé",
                ),
                preuves=Preuves(
                    capteurs=[
                        evidence(ctx.zone, SensorType.HUMIDITE, ctx.reading(SensorType.HUMIDITE)),
                        evidence(ctx.zone, SensorType.HUMIDITE, valeur=risk.humectation_h,
                                 unite="h", agregat="duree_au_dessus", seuil=seuil),
                    ],
                    prevision=[
                        PreuvePrevision(grandeur=g, horizon="+6h", valeur=round(v, 2),
                                        modele=self.forecaster.name)
                        for g, v in (("humidite", hr6), ("temperature", t6))
                    ],
                ),
            )
        ]  # fmt: skip

    def _preventive(self, ctx: Ctx) -> list[Proposal]:
        cfg = ctx.gh.cfg.prevision
        pred = self.predictions.get(ctx.zone)
        rid = "prevision.humidite.ventilation_preventive"
        act = ctx.act(Actuator.VENTILO)
        if pred is None or ctx.jour or act is None or ("humidite", "+6h") not in pred:
            return []
        hr6 = pred[("humidite", "+6h")]
        fired = ctx.zs.rule_fired.get(rid)
        if hr6 <= cfg.hr_max_nuit or (fired and ctx.now - fired < timedelta(hours=1)):
            return []
        msg = (
            f"HR prévue à +6 h {fmt(hr6)} % > {cfg.hr_max_nuit:g} % la nuit "
            f"→ ventilation préventive {cfg.ventilation_s / 60:g} min"
        )
        order = (
            Order(Actuator.VENTILO, "pwm", 100.0, cfg.ventilation_s, msg)
            if act.commande == "pwm"
            else Order(Actuator.VENTILO, "on", None, cfg.ventilation_s, msg)
        )
        hr = ctx.reading(SensorType.HUMIDITE)
        return [
            Proposal(
                zone=ctx.zone,
                regle=rule(rid),
                niveau=2,
                type="exceptionnelle",
                explication=msg,
                orders=[order],
                preuves=Preuves(
                    capteurs=[evidence(ctx.zone, SensorType.HUMIDITE, hr)] if hr else [],
                    prevision=[
                        PreuvePrevision(
                            grandeur="humidite",
                            horizon="+6h",
                            valeur=round(hr6, 2),
                            modele=self.forecaster.name,
                        )
                    ],
                    consignes=ctx.sp.as_evidence() if ctx.sp else {},
                ),
            )
        ]


# --- CLI --------------------------------------------------------------------------------


def _load_data(args):
    if args.donnees:
        import pandas as pd

        path = args.donnees
        return pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    from sim.dataset import generate

    return generate(days=args.sim_jours, seed=args.seed, saison=args.saison)


def main() -> None:
    from common.paths import resolve
    from sim.dataset import SEASONS

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train", help="entraîner le GRU (ONNX) ou LightGBM")
    e = sub.add_parser("evaluate", help="persistance, LightGBM (et GRU) sur le bloc de test")
    c = sub.add_parser("campagne", help="banc P4 : graines × saisons du simulateur (docs/24)")
    for p in (t, e):
        src = p.add_mutually_exclusive_group(required=True)
        src.add_argument("--donnees", type=Path, help="table large .parquet / .csv (colonne ts)")
        src.add_argument("--sim-jours", type=int, help="historique simulé (sim.dataset)")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--saison", choices=list(SEASONS), help="départ du simulateur")
    t.add_argument("--modele", choices=["gru", "lgbm"], default="gru")
    t.add_argument("--out", type=Path, default=Path("edge/models/forecast"))
    t.add_argument("--nom", default=None, help="défaut : gru-v1 / lgbm-v1")
    t.add_argument("--test", type=float, default=TEST_FRAC,
                   help="bloc de test final, jamais utilisé pour choisir (0 : aucun)")  # fmt: skip
    for p in (t, c):
        p.add_argument("--epochs", type=int, default=30)
        p.add_argument("--hidden", type=int, default=64)
        p.add_argument("--device", default="cpu")
    e.add_argument("--test", type=float, default=TEST_FRAC, help="part finale de chaque zone")
    e.add_argument("--gru", type=Path, help="dossier d'un GRU ONNX à comparer")
    e.add_argument("--out", type=Path, help="écrire les résultats en JSON")
    c.add_argument("--graines", type=int, nargs="+", default=[0, 1, 2, 3, 4])
    c.add_argument("--saisons", nargs="+", choices=list(SEASONS), default=list(SEASONS))
    c.add_argument("--sim-jours", type=int, default=60)
    c.add_argument("--sans-gru", action="store_true", help="références seules (sans torch)")
    c.add_argument("--out", type=Path, default=Path("runs/forecast_p4"))
    args = parser.parse_args()
    journaux.configurer()

    if args.cmd == "campagne":
        from .forecast_baselines import campaign, markdown_campaign

        kw = {} if args.sans_gru else {"epochs": args.epochs, "hidden": args.hidden,
                                       "device": args.device}  # fmt: skip
        res = campaign(args.graines, args.saisons, args.sim_jours, resolve(args.out),
                       gru=not args.sans_gru, **kw)  # fmt: skip
        print(markdown_campaign(res["agregat"], res["verdict"]))
        return

    df = _load_data(args)
    if args.cmd == "evaluate":
        from .forecast_baselines import evaluate, markdown

        res = evaluate(df, args.test, args.gru)
        print(markdown(res))
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(res, indent=2, ensure_ascii=False))
        return

    out = resolve(args.out)
    if args.modele == "lgbm":
        from .forecast_baselines import LGBMModel

        frames, _ = _split(df, 0.0)
        LGBMModel(args.nom or "lgbm-v1").fit(frames).save(out)
        print(f"modèle : {out / META_FILE}")
        return
    res = train(df, out, args.nom or "gru-v1", args.epochs, args.hidden,
                test_frac=args.test, device=args.device, seed=args.seed)  # fmt: skip
    print(f"meilleure époque (bloc de sélection) : {res['epoque']}")
    for block in ("selection", "test"):
        for k, v in res.get(block, {}).items():
            print(f"MAE {block} {k} : {v:.3f}")
    print(f"modèle : {out / MODEL_FILE}")


if __name__ == "__main__":
    main()
