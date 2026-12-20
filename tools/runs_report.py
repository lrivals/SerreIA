"""List of the MLflow runs, PC and Colab, in reports/runs.md (docs/18 V8).

python -m tools.runs_report [--store NOM=chemin.db]… [--out reports/runs.md]
`make runs-report`, also run at the end of `make harvest`.

Reads the SQLite stores of MLflow directly, read-only: `mlruns/mlflow.db` (PC) and
`mlruns/colab/mlflow.db` (Colab, harvested from the Drive). No MLflow import, so no schema
migration on a base written by another MLflow version, and no write to a harvested base.
One row per run: id, name, experiment, start (UTC), duration, status, key parameters of the
configuration and main metrics. Deleted runs are left out.
"""

import argparse
import math
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORES = {"PC": ROOT / "mlruns" / "mlflow.db", "Colab": ROOT / "mlruns" / "colab" / "mlflow.db"}
OUT = ROOT / "reports" / "runs.md"

# Parameters shown (flattened configuration, vision.train.config.flatten), in this order;
# the others stay in MLflow. Hashes are shortened.
KEY_PARAMS = (
    "model.backbone",
    "model",
    "data.sources",
    "augment.level",
    "augment.background.enabled",
    "train.epochs",
    "train.select_metric",
    "yolo.epochs",
    "yolo.imgsz",
    "seed",
    "taxonomy_version",
    "index_sha256",
    "data_sha256",
    "git_commit",
)
HASH_PARAMS = ("index_sha256", "data_sha256", "git_commit")
# Main metrics (full match): best validation score (classifier), final metrics of the
# detector per eval set, cross-domain evaluation (vision.eval.cross_domain_eval).
MAIN_METRICS = tuple(
    re.compile(p)
    for p in (
        r"best_val(_xdomain)?/.+",
        r"(val|test)(_plantdoc)?/(mAP50|mAP50-95|precision|recall)",
        r"test(_xdomain)?/all/(sante|classe)/f1_macro",
        r"test_xdomain/all/sante/(recall_anormal|auroc|specificite_seuil|recall_seuil)",
    )
)


@dataclass
class Run:
    run_id: str
    name: str
    experiment: str
    status: str
    start_ms: int | None
    end_ms: int | None
    params: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)


def read_runs(db: Path) -> list[Run]:
    """Runs of a SQLite MLflow store (most recent first), opened read-only."""
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT r.run_uuid, r.name, e.name, r.status, r.start_time, r.end_time "
            "FROM runs r LEFT JOIN experiments e ON e.experiment_id = r.experiment_id "
            "WHERE r.lifecycle_stage != 'deleted' "
            "ORDER BY r.start_time DESC, r.run_uuid"
        ).fetchall()
        runs = {r[0]: Run(r[0], r[1] or "", r[2] or "", r[3] or "", r[4], r[5]) for r in rows}
        for key, value, run_id in con.execute("SELECT key, value, run_uuid FROM params"):
            if run_id in runs:
                runs[run_id].params[key] = value
        for key, value, is_nan, run_id in con.execute(
            "SELECT key, value, is_nan, run_uuid FROM latest_metrics"
        ):
            if run_id in runs:
                runs[run_id].metrics[key] = math.nan if is_nan else float(value)
    finally:
        con.close()
    return list(runs.values())


def key_params(params: dict[str, str]) -> list[tuple[str, str]]:
    out = []
    for k in KEY_PARAMS:
        if k in params:
            v = params[k]
            out.append((k, v[:12] if k in HASH_PARAMS else v))
    return out


def main_metrics(metrics: dict[str, float]) -> list[tuple[str, float]]:
    keep = [k for k in metrics if any(p.fullmatch(k) for p in MAIN_METRICS)]
    return [(k, metrics[k]) for k in sorted(keep)]


def _cell(text: str) -> str:
    return text.replace("|", r"\|").replace("\n", " ")


def _date(ms: int | None) -> str:
    return "—" if ms is None else f"{datetime.fromtimestamp(ms / 1000, UTC):%Y-%m-%d %H:%M}"


def _duration(start: int | None, end: int | None) -> str:
    if start is None or end is None or end < start:
        return "—"
    s = round((end - start) / 1000)
    if s < 60:
        return f"{s} s"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m:02d}" if h else f"{m} min"


def _value(v: float) -> str:
    return "nan" if math.isnan(v) else f"{v:.4g}"


def run_row(run: Run) -> str:
    config = "<br>".join(f"`{k}`={_cell(v)}" for k, v in key_params(run.params)) or "—"
    metrics = "<br>".join(f"`{k}` {_value(v)}" for k, v in main_metrics(run.metrics)) or "—"
    cells = (
        f"`{run.run_id[:8]}`",
        _cell(run.name) or "—",
        _cell(run.experiment) or "—",
        _date(run.start_ms),
        _duration(run.start_ms, run.end_ms),
        run.status.lower() or "—",
        config,
        metrics,
    )
    return "| " + " | ".join(cells) + " |"


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def report(stores: dict[str, Path], today: str | None = None) -> str:
    today = today or f"{datetime.now():%d/%m/%Y}"
    lines = [
        "# Runs MLflow",
        "",
        f"Généré le {today} par `make runs-report` (`python -m tools.runs_report`), aussi "
        "lancé à la fin de `make harvest`. Ne pas éditer : régénéré à chaque fois. Les runs "
        "Colab arrivent par `make harvest` ([docs/data-drive.md](../docs/data-drive.md)).",
        "",
        "Une ligne par run, le plus récent d'abord. Début en UTC. Configuration : paramètres "
        "clés seulement (le reste dans `make mlflow`). Métriques : meilleur score de "
        "validation, métriques finales du détecteur, évaluation croisée (`all`).",
    ]
    for label, db in stores.items():
        lines += ["", f"## {label} — `{_rel(db)}`", ""]
        if not db.is_file():
            lines.append("Base absente (aucun run, ou `make harvest` pas encore lancé).")
            continue
        try:
            runs = read_runs(db)
        except sqlite3.Error as e:
            print(f"{db}: illisible ({e})", file=sys.stderr)
            lines.append(f"Base illisible : {_cell(str(e))}.")
            continue
        if not runs:
            lines.append("Aucun run.")
            continue
        lines += [
            f"{len(runs)} run{'s' if len(runs) > 1 else ''}.",
            "",
            "| run | nom | expérience | début (UTC) | durée | statut | configuration | métriques |",
            "|---|---|---|---|---|---|---|---|",
        ]
        lines += [run_row(r) for r in runs]
    return "\n".join(lines) + "\n"


def _store(arg: str) -> tuple[str, Path]:
    label, sep, path = arg.partition("=")
    if not sep or not label or not path:
        raise argparse.ArgumentTypeError(f"NOM=chemin.db attendu, reçu {arg!r}")
    return label, Path(path)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--store",
        type=_store,
        action="append",
        help="NOM=chemin.db, répétable (défaut : PC et Colab)",
    )
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    stores = dict(args.store) if args.store else STORES
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report(stores), encoding="utf-8")
    print(f"{args.out} écrit")


if __name__ == "__main__":
    main()
