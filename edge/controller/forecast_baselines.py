"""Forecast baselines before the GRU (docs/22 L14): persistence, LightGBM, evaluation.

    python -m edge.controller.forecast evaluate --sim-jours 60
    python -m edge.controller.forecast train --modele lgbm --sim-jours 60

- `Persistence`: the last value. `SeasonalPersistence`: the value 24 h before the target
  time. The skill score of a model is `1 − RMSE / RMSE_persistance`: 0 for the persistence
  itself by construction, > 0 only when the model beats it.
- `LGBMModel`: one LightGBM regressor per (target, horizon) on engineered features of the
  past only: lags 10–60 min, rolling means 30/60/120 min, inside − outside temperature,
  minutes since the last change of each actuator (the worst errors are at fan switches,
  `2025-cebolla-alemany#013.1`, `#005.2`). Runs on the Pi without torch (`LGBMForecaster`,
  same `predict` as the ONNX `Forecaster`, chosen by `meta.json["type"]`).
- `evaluate`: chronological blocks per zone (`forecast.chrono_blocks`: train, selection,
  test, 24 h gap before each), LightGBM fitted on the train block, every model scored on the
  same test rows, those whose 24 h input window lies inside the test block. MAE / RMSE /
  skill per target, horizon and model.
- `campaign` (docs/24 P4): the same over seeds × seasons of the simulator, mean ± std over
  the seeds, train → test drift of the targets (`split_shift`, KS on effective sizes) and
  the verdict on the GRU against LightGBM (`verdict`). The GRU is only deployed if it
  beats LightGBM on this test (docs/22 L14). On the simulator the models learn the equations
  of the simulator: only the comparison on real data counts.
"""

import json
import math
from pathlib import Path

import numpy as np

from .forecast import (
    ACTUATORS,
    DERIVED,
    GAP,
    META_FILE,
    MODEL_FILE,
    SEL_FRAC,
    SENSORS,
    STEP,
    TARGETS,
    TEST_FRAC,
    WINDOW,
    Norm,
    prepare,
    split_blocks,
)

HORIZONS = {"+10min": 1, "+1h": 6, "+6h": 36}  # in 10 min steps
SEASON = 144  # 24 h
LAGS = range(1, 7)  # 10 to 60 min
ROLLING = (3, 6, 12)  # 30, 60, 120 min
MIN_ROWS = max(ROLLING)  # rows of history needed for one prediction
LGBM_PARAMS = dict(learning_rate=0.05, num_leaves=31, min_data_in_leaf=20, verbose=-1)
LGBM_ROUNDS = 300
MODELS = ("persistance", "persistance_24h", "lgbm", "gru")


# --- baselines ----------------------------------------------------------------------------


class Persistence:
    name = "persistance"

    @staticmethod
    def predict_grid(grid, target: str, h: int):
        return grid[target]


class SeasonalPersistence:
    name = "persistance_24h"

    @staticmethod
    def predict_grid(grid, target: str, h: int):
        return grid[target].shift(SEASON - h)  # value at (t + h) − 24 h


# --- LightGBM -----------------------------------------------------------------------------


def lgbm_features(grid):
    """Features at each row from that row and the past only (no look-ahead)."""
    import pandas as pd

    cols = {}
    for c in SENSORS + ["t_ext", "vision_anomalie", "surface_verte"] + DERIVED:
        if c in grid.columns:
            cols[c] = grid[c]
    for c in TARGETS:
        for k in LAGS:
            cols[f"{c}_lag{k}"] = grid[c].shift(k)
        for w in ROLLING:
            cols[f"{c}_moy{w}"] = grid[c].rolling(w, min_periods=1).mean()
    cols["ecart_ext"] = grid["temperature"] - grid["t_ext"]
    for a in ACTUATORS:
        cols[a] = grid[a]
        cols[f"{a}_depuis_min"] = _minutes_since_change(grid[a])
    return pd.DataFrame(cols, index=grid.index)


def _minutes_since_change(s):
    """Minutes since the value of an actuator state last changed (NaN before any value)."""
    import pandas as pd

    v = s.to_numpy(float)
    out = np.full(len(v), np.nan)
    since, prev = np.nan, np.nan
    step_min = STEP.total_seconds() / 60
    for i, x in enumerate(v):
        if np.isnan(x):
            since = since + step_min if not np.isnan(since) else np.nan
        elif np.isnan(prev) or x != prev:
            since, prev = 0.0, x
        else:
            since += step_min
        out[i] = since
    return pd.Series(out, index=s.index)


def _targets(grid, target: str, h: int):
    return grid[target].shift(-h)


class LGBMModel:
    """One regressor per (target, horizon); targets missing in a zone are skipped."""

    def __init__(self, name: str = "lgbm-v1", params: dict | None = None):
        self.name = name
        self.params = {**LGBM_PARAMS, **(params or {})}
        self.boosters: dict[tuple[str, str], object] = {}
        self.features: list[str] = []

    def fit(self, grids: list, cuts: list[int] | None = None) -> "LGBMModel":
        """Fit on each grid up to its cut (rows whose target lies after the cut are
        dropped: no test value leaks into training)."""
        import lightgbm as lgb
        import pandas as pd

        feats = [lgbm_features(g) for g in grids]
        self.features = list(feats[0].columns)
        for t in TARGETS:
            for hname, h in HORIZONS.items():
                xs, ys = [], []
                for g, f, c in zip(grids, feats, cuts or [len(g) for g in grids], strict=True):
                    y = _targets(g, t, h)
                    keep = np.zeros(len(g), bool)
                    keep[: max(0, c - h)] = True
                    keep &= y.notna().to_numpy() & g[t].notna().to_numpy()
                    xs.append(f[keep])
                    ys.append(y[keep])
                x, y = pd.concat(xs), pd.concat(ys)
                if len(x) < 50:
                    continue  # target absent (no pH / EC in a soil zone…)
                data = lgb.Dataset(x[self.features], y.to_numpy(float))
                self.boosters[(t, hname)] = lgb.train(
                    {"objective": "regression", **self.params}, data, LGBM_ROUNDS
                )
        return self

    def predict_grid(self, grid, target: str, hname: str):
        import pandas as pd

        booster = self.boosters.get((target, hname))
        if booster is None:
            return pd.Series(np.nan, index=grid.index)
        f = lgbm_features(grid)[self.features]
        out = pd.Series(booster.predict(f), index=grid.index)
        return out.where(grid[target].notna())

    def save(self, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        files = {}
        for (t, h), b in self.boosters.items():
            name = f"lgbm_{t}_{h.strip('+')}.txt"
            b.save_model(str(out_dir / name))
            files[f"{t} {h}"] = name
        meta = {
            "type": "lgbm",
            "modele": self.name,
            "features": self.features,
            "horizons": HORIZONS,
            "step_s": STEP.total_seconds(),
            "fichiers": files,
        }
        (out_dir / META_FILE).write_text(json.dumps(meta, indent=2, ensure_ascii=False))
        stale = out_dir / MODEL_FILE  # a previous GRU in the same directory
        if stale.exists():
            stale.unlink()
        return out_dir / META_FILE


class LGBMForecaster:
    """Runtime of a saved `LGBMModel` (Pi, no torch); same interface as `Forecaster`."""

    def __init__(self, model_dir: Path):
        import lightgbm as lgb

        self.meta = json.loads((model_dir / META_FILE).read_text())
        self.name = self.meta["modele"]
        self.features = self.meta["features"]
        self.boosters = {
            tuple(k.split(" ")): lgb.Booster(model_file=str(model_dir / f))
            for k, f in self.meta["fichiers"].items()
        }

    def predict(self, frame) -> dict[tuple[str, str], float] | None:
        """Forecast from a wide history frame; None without enough recent data."""
        grid = prepare(frame)
        if len(grid) < MIN_ROWS or grid[SENSORS].iloc[-MIN_ROWS:].notna().sum().sum() == 0:
            return None
        row = lgbm_features(grid).iloc[[-1]][self.features]
        out = {}
        for (t, h), b in self.boosters.items():
            if not math.isnan(grid[t].iloc[-1]):
                out[(t, h)] = float(b.predict(row)[0])
        return out


# --- evaluation ---------------------------------------------------------------------------


def _gru_predictions(gru_dir: Path, grid, start: int):
    """+1 h / +6 h predictions of an ONNX GRU (`forecast.Forecaster`) at each row ≥ start,
    from the same grid and window as at runtime."""
    import onnxruntime as ort
    import pandas as pd

    meta = json.loads((gru_dir / META_FILE).read_text())
    norm, window = Norm(meta["mean"], meta["std"]), meta["window"]
    session = ort.InferenceSession(str(gru_dir / MODEL_FILE), providers=["CPUExecutionProvider"])
    x = norm.apply(grid, meta["features"])
    outputs = [tuple(o) for o in meta["outputs"]]
    preds = {o: pd.Series(np.nan, index=grid.index) for o in outputs}
    for i in range(max(start, window - 1), len(grid)):
        y = session.run(None, {"x": x[i - window + 1 : i + 1][None]})[0][0]
        for (t, h), v in zip(outputs, y, strict=True):
            preds[(t, h)].iloc[i] = v * norm.std[t] + norm.mean[t]
    return preds


def scored_rows(n: int, test: slice, window: int = WINDOW) -> np.ndarray:
    """Rows of a zone where every model is scored: the 24 h input window ending there lies
    inside the test block (as for the GRU), so no input or target comes from before it."""
    rows = np.zeros(n, bool)
    rows[min(n, test.start + window - 1) : test.stop] = True
    return rows


def evaluate(
    df,
    test_frac: float = TEST_FRAC,
    gru_dir: Path | None = None,
    lgbm=True,
    sel_frac: float = SEL_FRAC,
    gap: int = GAP,
) -> dict:
    """MAE, RMSE and skill score per (target, horizon, model) on the test block of each
    zone. All models are scored on the same rows: `scored_rows`, target known and every
    prediction available."""
    frames, blocks = split_blocks(df, sel_frac, test_frac, gap)
    model = LGBMModel().fit(frames, [b.train.stop for b in blocks]) if lgbm else None
    gru = gru_dir is not None and (gru_dir / MODEL_FILE).exists()
    gru_preds = None
    if gru:  # once per zone, from the first scored row
        gru_preds = [
            _gru_predictions(gru_dir, g, b.test.start + WINDOW - 1)
            for g, b in zip(frames, blocks, strict=True)
        ]
    results: dict = {}
    for t in TARGETS:
        for hname, h in HORIZONS.items():
            errs: dict[str, list] = {m: [] for m in MODELS}
            for z, (g, b) in enumerate(zip(frames, blocks, strict=True)):
                y = _targets(g, t, h).to_numpy(float)
                preds = {
                    "persistance": Persistence.predict_grid(g, t, h).to_numpy(float),
                    "persistance_24h": SeasonalPersistence.predict_grid(g, t, h).to_numpy(float),
                }
                if model is not None:
                    preds["lgbm"] = model.predict_grid(g, t, hname).to_numpy(float)
                if gru and hname in ("+1h", "+6h"):
                    preds["gru"] = gru_preds[z][(t, hname)].to_numpy(float)
                rows = scored_rows(len(g), b.test)
                rows &= ~np.isnan(y)
                for p in preds.values():
                    rows &= ~np.isnan(p)
                for m, p in preds.items():
                    errs[m].append(p[rows] - y[rows])
            ref = None
            for m in MODELS:
                e = np.concatenate(errs[m]) if errs[m] else np.array([])
                if len(e) == 0:
                    continue
                rmse = float(np.sqrt(np.mean(e**2)))
                if m == "persistance":
                    ref = rmse
                skill = 1 - rmse / ref if ref else float("nan")
                results.setdefault(f"{t} {hname}", {})[m] = {
                    "mae": float(np.mean(np.abs(e))),
                    "rmse": rmse,
                    "skill": skill,
                    "n": int(len(e)),
                }
    return results


def markdown(results: dict) -> str:
    models = [m for m in MODELS if any(m in r for r in results.values())]
    head = "| Cible, horizon | n | " + " | ".join(f"{m} RMSE (skill)" for m in models) + " |"
    lines = [head, "|" + "---|" * (len(models) + 2)]
    for key, r in results.items():
        n = next(iter(r.values()))["n"]
        cells = []
        for m in models:
            v = r.get(m)
            cells.append("—" if v is None else f"{v['rmse']:.3f} ({v['skill']:+.2f})")
        lines.append(f"| {key} | {n} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


# --- campaign (docs/24 P4) ---------------------------------------------------------------

P4_TARGETS = ("temperature", "humidite")
P4_HORIZONS = ("+1h", "+6h")
P4_MODELS = ("persistance", "persistance_24h", "lgbm", "gru")
WIN_SHARE = 0.8  # the GRU must beat LightGBM on at least 4 seeds out of 5


def drift(df, sel_frac: float = SEL_FRAC, test_frac: float = TEST_FRAC, gap: int = GAP):
    """Train → test drift of the P4 targets and of `t_ext`, per zone (`split_shift`, KS on
    the effective sizes): a shifted season makes the test harder than the selection."""
    import pandas as pd

    from sim.stats import effective_sample_size, split_shift

    frames, blocks = split_blocks(df, sel_frac, test_frac, gap)
    zones = sorted(df["zone"].unique()) if "zone" in df.columns else ["zone"]
    out = {}
    for zone, f, b in zip(zones, frames, blocks, strict=True):
        cols = [c for c in (*P4_TARGETS, "t_ext") if f[c].notna().any()]
        tr, te = f.iloc[b.train][cols], f.iloc[b.test][cols]
        n_eff = {c: (effective_sample_size(tr[c]), effective_sample_size(te[c])) for c in cols}
        out[zone] = split_shift(tr, te, cols, n_eff)
    return pd.concat(out) if out else pd.DataFrame()


def run_seed(df, out_dir: Path | None = None, gru: bool = True, seed: int | None = None,
             **train_kw) -> dict:  # fmt: skip
    """One seed of the campaign: GRU trained on the train block (best epoch on selection,
    `forecast.train`), every model scored on the test block, train → test drift."""
    res: dict = {}
    gru_dir = None
    if gru:
        from .forecast import train

        gru_dir = Path(out_dir) / "gru"
        res["gru"] = train(df, gru_dir, name=f"gru-graine{seed}", seed=seed, **train_kw)
    res["evaluation"] = evaluate(df, gru_dir=gru_dir)
    d = drift(df)
    res["derive"] = {
        " ".join(k): v for k, v in d[["ecart_std", "ks", "p"]].to_dict("index").items()
    }
    return res


def _mean_std(values: list[float]) -> tuple[float, float]:
    v = np.asarray(values, float)
    return float(v.mean()), float(v.std(ddof=1)) if len(v) > 1 else 0.0


def aggregate(runs: dict[str, dict[int, dict]]) -> dict:
    """runs[saison][graine] = `run_seed` result → per season and (target, horizon): mean ±
    std over the seeds of each model's RMSE and skill, the skill of the GRU against LightGBM
    (1 − RMSE_gru / RMSE_lgbm) and the number of seeds where it is > 0."""
    out: dict = {}
    for saison, seeds in runs.items():
        table: dict = {}
        for t in P4_TARGETS:
            for h in P4_HORIZONS:
                key = f"{t} {h}"
                ev = [r["evaluation"].get(key, {}) for r in seeds.values()]
                row: dict = {"graines": len(ev)}
                for m in P4_MODELS:
                    rmse = [e[m]["rmse"] for e in ev if m in e]
                    if len(rmse) == len(ev) and rmse:
                        row[m] = {
                            "rmse": _mean_std(rmse),
                            "skill": _mean_std([e[m]["skill"] for e in ev]),
                        }
                for m in ("lgbm", "gru"):
                    if m in row and "persistance" in row:
                        row[f"{m}_bat_persistance"] = sum(
                            e[m]["rmse"] < e["persistance"]["rmse"] for e in ev
                        )
                if "gru" in row and "lgbm" in row:
                    sk = [1 - e["gru"]["rmse"] / e["lgbm"]["rmse"] for e in ev]
                    row["skill_gru_lgbm"] = _mean_std(sk)
                    row["gru_bat_lgbm"] = sum(v > 0 for v in sk)
                table[key] = row
        out[saison] = table
    return out


def verdict(agg: dict, win_share: float = WIN_SHARE) -> dict:
    """docs/24 P4. `arret`: LightGBM beats the persistence on some seeds and not on others
    for one (target, horizon): the simulator does not separate them. `gru_retenu`: the GRU
    beats LightGBM on at least `win_share` of the seeds at +1 h and +6 h, for T° and HR, in
    every season. `hypothese_lgbm`: LightGBM beats the persistence on every seed."""
    arret, gru_ok, lgbm_ok, missing = [], True, True, False
    for saison, table in agg.items():
        for key, row in table.items():
            n = row["graines"]
            won = row.get("lgbm_bat_persistance")
            if won is None:
                missing = True
                continue
            if 0 < won < n:
                arret.append(f"{saison} {key}")
            lgbm_ok &= won == n
            if "gru_bat_lgbm" not in row:
                gru_ok = False
                missing = True
            else:
                gru_ok &= row["gru_bat_lgbm"] >= math.ceil(win_share * n - 1e-9)
    if arret:
        texte = (
            "Arrêt : le classement persistance / LightGBM change d'une graine à l'autre ("
            + ", ".join(arret)
            + ") ; le simulateur ne départage pas, attendre les données réelles."
        )
    elif missing:
        texte = "Incomplet : un modèle manque sur au moins une cible (GRU non entraîné ?)."
    elif gru_ok:
        texte = (
            "La GRU bat LightGBM sur au moins 4 graines sur 5, à +1 h et +6 h, T° et HR : retenue."
        )
    else:
        texte = "La GRU ne bat pas LightGBM de façon décidable : LightGBM reste le modèle."
    return {"arret": arret, "gru_retenu": bool(gru_ok and not arret and not missing),
            "hypothese_lgbm": bool(lgbm_ok and not missing), "texte": texte}  # fmt: skip


def _pm(v: tuple[float, float], digits: int = 3, sign: bool = False) -> str:
    f = f"{{:{'+' if sign else ''}.{digits}f}}"
    return f"{f.format(v[0])} ± {v[1]:.{digits}f}"


def markdown_campaign(agg: dict, verd: dict | None = None) -> str:
    """Table mean ± std over the seeds: RMSE of each model, skill of the GRU against
    LightGBM and the seeds it wins, per season."""
    names = {"persistance": "persistance", "persistance_24h": "persistance 24 h",
             "lgbm": "LightGBM", "gru": "GRU"}  # fmt: skip
    lines = []
    for saison, table in agg.items():
        n = next(iter(table.values()))["graines"] if table else 0
        lines += [f"**{saison}** ({n} graines) : RMSE, moyenne ± écart-type", ""]
        head = "| Cible, horizon | " + " | ".join(names.values())
        lines += [head + " | skill GRU / LightGBM | GRU > LightGBM | LightGBM > persistance |",
                  "|---|" + "---|" * (len(names) + 3)]  # fmt: skip
        for key, row in table.items():
            cells = [_pm(row[m]["rmse"]) if m in row else "—" for m in names]
            sk = _pm(row["skill_gru_lgbm"], 2, True) if "skill_gru_lgbm" in row else "—"
            won = f"{row['gru_bat_lgbm']}/{n}" if "gru_bat_lgbm" in row else "—"
            lw = f"{row['lgbm_bat_persistance']}/{n}" if "lgbm_bat_persistance" in row else "—"
            lines.append(f"| {key} | " + " | ".join(cells) + f" | {sk} | {won} | {lw} |")
        lines.append("")
    if verd:
        lines.append(f"**Verdict** : {verd['texte']}")
    return "\n".join(lines)


def campaign(
    graines: list[int],
    saisons: list[str],
    days: int,
    out_dir: Path,
    gru: bool = True,
    generate=None,
    **train_kw,
) -> dict:
    """Runs `run_seed` for each season × seed (one JSON per run in `out_dir`, reused if
    present: an interrupted campaign resumes), then writes `resultats.json` and
    `rapport.md` (table and verdict)."""
    import logging

    if generate is None:
        from sim.dataset import generate
    log = logging.getLogger(__name__)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    runs: dict = {}
    for saison in saisons:
        for g in graines:
            run_dir = out_dir / f"{saison}_graine{g}"
            path = run_dir / "resultat.json"
            if path.exists():
                runs.setdefault(saison, {})[g] = json.loads(path.read_text())
                continue
            log.info("campagne : %s, graine %d", saison, g)
            df = generate(days=days, seed=g, saison=saison)
            res = run_seed(df, run_dir, gru=gru, seed=g, **train_kw)
            run_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(res, indent=2, ensure_ascii=False))
            runs.setdefault(saison, {})[g] = res
    agg = aggregate(runs)
    verd = verdict(agg)
    meta = {"graines": graines, "saisons": saisons, "jours": days, "gru": gru,
            "marge_pas": GAP, "selection": SEL_FRAC, "test": TEST_FRAC, **train_kw}  # fmt: skip
    (out_dir / "resultats.json").write_text(
        json.dumps(
            {"parametres": meta, "agregat": agg, "verdict": verd}, indent=2, ensure_ascii=False
        )  # fmt: skip
    )
    (out_dir / "rapport.md").write_text(markdown_campaign(agg, verd) + "\n")
    return {"agregat": agg, "verdict": verd}
