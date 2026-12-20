"""Phase 1 report: A–E ablation table from the evaluations (docs/03 §4, §6).

python -m vision.eval.ablation_report [--registry reports/ablations.json] [--base A_baseline]
Reads reports/<run_id>/metrics.json (written by cross_domain_eval) for every run of every
ablation of the registry and writes reports/phase1.md.

Variance (docs/18 V3): an ablation may have several runs, one per seed
(`train_classifier --seeds 42 43 44`). The table shows mean ± standard deviation, and a 95 %
bootstrap interval of the mean is computed on DECISION (by default AUROC sante on PlantDoc).
An ablation is "retenue" only if its interval lies above the base's without overlapping it.
"""

import argparse
import json
import math
from datetime import date
from pathlib import Path

import numpy as np

from vision.train.config import ROOT

REPORTS_DIR = ROOT / "reports"
# {"A_baseline": "<run_id>", "B_strong_aug": ["<run seed 42>", "<run seed 43>", ...], ...}
REGISTRY = REPORTS_DIR / "ablations.json"
# (column title, split, metric)
COLUMNS = (
    ("F1 sante (test)", "test", "sante/f1_macro"),
    ("F1 classe (test)", "test", "classe/f1_macro"),
    ("rappel anormal (PlantDoc)", "test_xdomain", "sante/recall_anormal"),
    ("F1 sante (PlantDoc)", "test_xdomain", "sante/f1_macro"),
    ("AUROC sante (PlantDoc)", "test_xdomain", "sante/auroc"),
    ("spécificité au seuil val_xdomain (PlantDoc)", "test_xdomain", "sante/specificite_seuil"),
    ("rappel au seuil val_xdomain (PlantDoc)", "test_xdomain", "sante/recall_seuil"),
    ("F1 classe (PlantDoc)", "test_xdomain", "classe/f1_macro"),
    ("top-3 classe (PlantDoc)", "test_xdomain", "classe/top3"),
    ("ECE sante (PlantDoc)", "test_xdomain", "sante/ece"),
)
# Exit criteria of phase 1 (docs/03 §6): (label, split, metric, minimum)
CRITERIA = (
    ("F1 sante in-domain ≥ 0,97", "test", "sante/f1_macro", 0.97),
    ("rappel « anormal » PlantDoc ≥ 0,80", "test_xdomain", "sante/recall_anormal", 0.80),
    # docs/18 V2: the recall alone rewards an "anormal" bias (docs/14 §5).
    (
        "spécificité PlantDoc ≥ 0,85 au seuil réglé sur val_xdomain",
        "test_xdomain",
        "sante/specificite_seuil",
        0.85,
    ),
)
# Metric that decides whether an ablation is kept (docs/18 V3): threshold-free and out of
# domain, the in-domain test being saturated (docs/14 §1). (label, split, metric)
DECISION = ("AUROC sante (PlantDoc)", "test_xdomain", "sante/auroc")
BASE = "A_baseline"
LOWER_IS_BETTER = {"sante/ece", "classe/ece"}
N_BOOT = 10_000


def load_registry(path: Path = REGISTRY) -> dict[str, str | list[str]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_registry(registry: dict[str, str | list[str]], path: Path = REGISTRY) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_ids(entry: str | list[str]) -> list[str]:
    """Runs of one registry entry: a run id, or a list (one per seed)."""
    return [entry] if isinstance(entry, str) else list(entry)


def add_run(registry: dict[str, str | list[str]], name: str, run_id: str) -> None:
    """Adds one more seed to an ablation of the registry (no duplicate)."""
    ids = run_ids(registry.get(name, []))
    if run_id not in ids:
        ids.append(run_id)
    registry[name] = ids[0] if len(ids) == 1 else ids


def bootstrap_ci(
    values, n_boot: int = N_BOOT, alpha: float = 0.05, seed: int = 0
) -> tuple[float, float, float]:
    """(mean, low, high): percentile bootstrap interval of the mean of the per-seed values.

    NaN values are dropped; with a single value the interval is that point, with none NaN.
    """
    v = np.asarray([x for x in values if not math.isnan(x)], dtype=float)
    if v.size == 0:
        return math.nan, math.nan, math.nan
    if v.size == 1:
        return float(v[0]), float(v[0]), float(v[0])
    rng = np.random.default_rng(seed)
    means = v[rng.integers(0, v.size, (n_boot, v.size))].mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return float(v.mean()), float(lo), float(hi)


def verdict(
    ci: tuple[float, float, float], base_ci: tuple[float, float, float], n: int, n_base: int,
    lower_is_better: bool = False,
) -> str:  # fmt: skip
    """Decision of docs/18 V3: kept only if the interval does not overlap the base's."""
    if n < 2 or n_base < 2:
        return "non décidable (moins de 2 graines)"
    (_, lo, hi), (_, blo, bhi) = ci, base_ci
    if any(math.isnan(x) for x in (lo, hi, blo, bhi)):
        return "non décidable (métrique absente)"
    better, worse = (hi < blo, lo > bhi) if lower_is_better else (lo > bhi, hi < blo)
    if better:
        return "✅ retenue"
    if worse:
        return "❌ dégradation"
    return "non retenue (IC recouvre la base)"


def _metric(results: dict, split: str, metric: str) -> float:
    return results.get(split, {}).get("all", {}).get(metric, math.nan)


def _values(results: list[dict], split: str, metric: str) -> list[float]:
    return [_metric(r, split, metric) for r in results]


def _fmt(v: float) -> str:
    return "—" if math.isnan(v) else f"{v:.3f}"


def _fmt_seeds(values: list[float]) -> str:
    v = [x for x in values if not math.isnan(x)]
    if len(v) < 2:
        return _fmt(v[0] if v else math.nan)
    return f"{np.mean(v):.3f} ± {np.std(v, ddof=1):.3f}"


def phase1_markdown(
    runs: dict[str, str | list[str]],
    reports_dir: Path = REPORTS_DIR,
    base: str = BASE,
    decision: tuple[str, str, str] = DECISION,
) -> str:
    rows, missing = [], []  # rows: (name, run ids found, results of each run)
    for name, entry in sorted(runs.items()):
        found, results = [], []
        for run_id in run_ids(entry):
            path = reports_dir / run_id / "metrics.json"
            if not path.exists():
                missing.append(f"{name} ({run_id})")
                continue
            found.append(run_id)
            results.append(json.loads(path.read_text(encoding="utf-8"))["results"])
        if found:
            rows.append((name, found, results))

    lines = [
        "# Phase 1 — ablations du classifieur",
        "",
        f"Généré le {date.today():%d/%m/%Y} par `python -m vision.eval.ablation_report` "
        "(voir [docs/03-classifieur.md](../docs/03-classifieur.md) §4). Avec plusieurs "
        "graines : moyenne ± écart-type.",
        "",
        "| ablation | run | graines | " + " | ".join(c[0] for c in COLUMNS) + " |",
        "|---|---|---" + "|---" * len(COLUMNS) + "|",
    ]
    for name, found, results in rows:
        vals = [_fmt_seeds(_values(results, split, m)) for _, split, m in COLUMNS]
        ids = ", ".join(f"`{r[:8]}`" for r in found)
        lines.append(f"| {name} | {ids} | {len(found)} | " + " | ".join(vals) + " |")

    label, split, metric = decision
    lines += [
        "",
        f"## Variance et décision : {label}, IC bootstrap 95 % de la moyenne",
        "",
        f"Base : **{base}**. Une ablation n'est retenue que si son intervalle ne recouvre pas "
        "celui de la base (au moins 2 graines de chaque côté, docs/18 V3).",
        "",
        "| ablation | graines | moyenne | IC 95 % | décision |",
        "|---|---|---|---|---|",
    ]
    by_name = {name: results for name, _, results in rows}
    base_res = by_name.get(base, [])
    base_ci = bootstrap_ci(_values(base_res, split, metric))
    for name, found, results in rows:
        mean, lo, hi = ci = bootstrap_ci(_values(results, split, metric))
        if name == base:
            decided = "base"
        elif not base_res:
            decided = "non décidable (base absente)"
        else:
            decided = verdict(ci, base_ci, len(found), len(base_res), metric in LOWER_IS_BETTER)
        interval = "—" if len(found) < 2 or math.isnan(lo) else f"[{lo:.3f} ; {hi:.3f}]"
        lines.append(f"| {name} | {len(found)} | {_fmt(mean)} | {interval} | {decided} |")

    lines += ["", "## Critères de sortie (§6)", ""]
    for name, _, results in rows:
        checks = []
        for label, split, metric, minimum in CRITERIA:
            v = bootstrap_ci(_values(results, split, metric))[0]
            ok = not math.isnan(v) and v >= minimum
            checks.append(f"{'✅' if ok else '❌'} {label} ({_fmt(v)})")
        lines.append(f"- **{name}** : " + " ; ".join(checks))
    if missing:
        lines += ["", "Évaluations manquantes : " + ", ".join(missing) + "."]
    lines += [
        "",
        "Détail par run (matrices de confusion, planches Grad-CAM) : `reports/<run_id>/` "
        "(non versionné ; `make harvest` depuis Colab).",
        "",
    ]
    return "\n".join(lines)


def write_phase1_report(
    runs: dict[str, str | list[str]] | None = None,
    reports_dir: Path = REPORTS_DIR,
    out: Path | None = None,
    base: str = BASE,
    decision: tuple[str, str, str] = DECISION,
) -> Path:
    runs = load_registry(reports_dir / "ablations.json") if runs is None else runs
    out = out or reports_dir / "phase1.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(phase1_markdown(runs, reports_dir, base, decision), encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--base", default=BASE, help="ablation de référence (défaut : %(default)s)")
    parser.add_argument(
        "--metric",
        default=f"{DECISION[1]}:{DECISION[2]}",
        metavar="SPLIT:METRIQUE",
        help="métrique de décision (défaut : %(default)s)",
    )
    args = parser.parse_args()
    split, _, metric = args.metric.partition(":")
    decision = (f"{metric} ({split})", split, metric) if metric else DECISION
    out = write_phase1_report(
        load_registry(args.registry), args.registry.parent, base=args.base, decision=decision
    )
    print(out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
