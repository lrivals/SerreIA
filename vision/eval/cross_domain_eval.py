"""In-domain (test) and cross-domain (test_xdomain, PlantDoc) evaluation (docs/03 §4).

The sante threshold is chosen on val_xdomain (specificity >= 0.85, on the probabilities
calibrated by runs/<run>/temperature.json when present) and applied to test_xdomain: its
recall and specificity there are the exit criterion of docs/18 V2.

python -m vision.eval.cross_domain_eval --run <mlflow_run_id>
python -m vision.eval.cross_domain_eval --checkpoint runs/<id>/best.pt [--subset 256]
Writes reports/<run>/metrics.json, summary.md and confusion matrices per source.
"""

import argparse
import json
import logging
from pathlib import Path

import mlflow
import numpy as np
import pandas as pd
import torch
from matplotlib.figure import Figure

from vision.datasets.dataset import LabelSpace, load_index, stratified_subset
from vision.eval.metrics import (
    ANORMAL,
    SPEC_MIN,
    Predictions,
    collect_predictions,
    compute_metrics,
    confusion,
    espece_metrics,
    rates_at,
    sante_metrics,
    threshold_at_specificity,
)
from vision.eval.temperature import read_temperature, softmax
from vision.train.config import ROOT, resolve
from vision.train.train_classifier import (
    RUNS_DIR,
    load_checkpoint,
    make_loader,
    pick_device,
    setup_mlflow,
)

log = logging.getLogger(__name__)

REPORTS_DIR = ROOT / "reports"
XDOMAIN_SPLITS = ("val_xdomain", "test_xdomain")
SUMMARY_KEYS = (
    "sante/recall_anormal",
    "sante/specificite",
    "sante/recall_seuil",
    "sante/specificite_seuil",
    "sante/precision_anormal",
    "sante/f1_macro",
    "sante/auroc",
    "sante/ece",
    "espece/accuracy",
    "espece/f1_macro",
    "classe/f1_macro",
    "classe/top3",
    "classe/ece",
)


def common_classes(df: pd.DataFrame, cfg: dict, labels: LabelSpace) -> list[str]:
    """Classes present both in PlantDoc and in the training sources of the run."""
    xdomain = set(df.loc[df["split"].isin(XDOMAIN_SPLITS), "classe"].astype(str))
    trained = set(
        df.loc[
            (df["split"] == "train") & df["source"].isin(cfg["data"]["sources"]), "classe"
        ].astype(str)
    )
    return sorted(xdomain & trained & set(labels.classes))


def evaluate_split(
    model, labels: LabelSpace, cfg: dict, df: pd.DataFrame, device, restrict=None
) -> tuple[dict, dict[str, Predictions], Predictions]:
    """Metrics overall, per source and on ambiguous rows; predictions per source and all."""
    preds = collect_predictions(model, make_loader(df, labels, cfg, train=False), device)
    out = {"all": compute_metrics(preds, labels, restrict)}
    sources = df["source"].astype(str).to_numpy()
    per_source = {}
    for s in sorted(set(sources)):
        sub = preds.subset(sources == s)
        per_source[s] = sub
        out[s] = compute_metrics(sub, labels, restrict)
    amb = df["ambigu"].to_numpy(bool)
    if amb.any():  # no classe output for them: sante and espece only (docs/02 §2)
        sub = preds.subset(amb)
        out["ambigu"] = {**sante_metrics(sub), **espece_metrics(sub), "n": float(amb.sum())}
    return out, per_source, preds


def sante_threshold(
    val: Predictions, test: Predictions, temperature: float = 1.0, spec_min: float = SPEC_MIN
) -> dict:
    """Threshold on the calibrated p_anormal reaching spec_min on val (val_xdomain), and the
    rates it gives on val and on test (test_xdomain), docs/18 V2."""

    def p_anormal(pr: Predictions) -> np.ndarray:
        return softmax(pr.logits["sante"].astype(np.float64) / temperature)[:, ANORMAL]

    seuil = threshold_at_specificity(p_anormal(val), val.target("sante"), spec_min)
    out = {"seuil": seuil, "temperature": temperature, "specificite_min": spec_min}
    for name, pr in (("val_xdomain", val), ("test_xdomain", test)):
        out[name] = rates_at(p_anormal(pr), pr.target("sante"), seuil)
    return out


def plot_confusion(cm: np.ndarray, names: list[str], title: str, path: Path) -> None:
    keep = (cm.sum(0) + cm.sum(1)) > 0  # hide classes absent from this source
    cm, names = cm[keep][:, keep], [n for n, k in zip(names, keep, strict=True) if k]
    norm = cm / np.maximum(cm.sum(1, keepdims=True), 1)
    size = max(4.0, 0.28 * len(names) + 2)
    fig = Figure(figsize=(size, size))
    ax = fig.subplots()
    ax.imshow(norm, cmap="Blues", vmin=0, vmax=1)
    ax.set_xticks(range(len(names)), names, rotation=90, fontsize=6)
    ax.set_yticks(range(len(names)), names, fontsize=6)
    ax.set_xlabel("prédit")
    ax.set_ylabel("réel")
    ax.set_title(title)
    if len(names) <= 6:
        for i in range(len(names)):
            for j in range(len(names)):
                ax.text(j, i, int(cm[i, j]), ha="center", va="center", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=150)


def summary_table(results: dict) -> str:
    rows = [(f"{split} / {group}", m) for split, r in results.items() for group, m in r.items()]
    head = "| jeu | n | " + " | ".join(SUMMARY_KEYS) + " |"
    sep = "|---" * (len(SUMMARY_KEYS) + 2) + "|"
    lines = [head, sep]
    for name, m in rows:
        vals = [f"{m[k]:.3f}" if k in m and not np.isnan(m[k]) else "—" for k in SUMMARY_KEYS]
        lines.append(f"| {name} | {int(m.get('n', 0))} | " + " | ".join(vals) + " |")
    return "\n".join(lines) + "\n"


def run_eval(ckpt_path: Path, device, subset: int = 0, out_dir: Path | None = None) -> dict:
    model, labels, cfg = load_checkpoint(ckpt_path, device)
    index = resolve(cfg["data"]["index"])
    full = load_index(index)
    restrict = common_classes(full, cfg, labels)
    splits = {
        "test": full[(full["split"] == "test") & full["source"].isin(cfg["data"]["sources"])],
        "val_xdomain": full[full["split"] == "val_xdomain"],
        "test_xdomain": full[full["split"] == "test_xdomain"],
    }
    run_name = ckpt_path.parent.name
    out_dir = out_dir or REPORTS_DIR / run_name
    out_dir.mkdir(parents=True, exist_ok=True)

    results, all_preds = {}, {}
    for split, df in splits.items():
        if split == "val_xdomain" and df.empty:  # index built before docs/18 V2
            log.warning("pas de val_xdomain dans l'index : seuil sante non choisi")
            continue
        df = df.reset_index(drop=True)
        if subset:
            df = stratified_subset(df, subset, cfg["seed"])
        log.info("%s : %d images", split, len(df))
        # Classe metrics on PlantDoc only make sense on the classes it shares with training.
        r, per_source, all_preds[split] = evaluate_split(
            model, labels, cfg, df, device, restrict if split in XDOMAIN_SPLITS else None
        )
        results[split] = r
        for source, preds in per_source.items():
            for head in ("sante", "classe"):
                names = list(labels.vocab(head))
                cm = confusion(preds, head, len(names))
                if not cm.any():
                    continue
                plot_confusion(
                    cm,
                    names,
                    f"{head} — {split} / {source}",
                    out_dir / f"cm_{split}_{source}_{head}.png",
                )

    seuil = None
    if "val_xdomain" in all_preds:
        seuil = sante_threshold(
            all_preds["val_xdomain"], all_preds["test_xdomain"], read_temperature(ckpt_path)
        )
        log.info("seuil sante %s", seuil)
        if not np.isnan(seuil["seuil"]):
            results["test_xdomain"]["all"].update(
                {
                    "sante/seuil_val_xdomain": seuil["seuil"],
                    "sante/recall_seuil": seuil["test_xdomain"]["recall"],
                    "sante/specificite_seuil": seuil["test_xdomain"]["specificite"],
                }
            )
    payload = {
        "checkpoint": str(ckpt_path),
        "seuil_sante": seuil,
        "config": cfg,
        "taxonomy_version": labels.taxonomy_version,
        "classes_communes_plantdoc": restrict,
        "results": results,
    }
    (out_dir / "metrics.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    (out_dir / "summary.md").write_text(
        f"# Évaluation `{run_name}`\n\n{summary_table(results)}\n"
        f"Classes `classe` sur test_xdomain : {len(restrict)} classes communes avec PlantDoc.\n"
        + seuil_line(seuil),
        encoding="utf-8",
    )
    log.info("rapport écrit dans %s", out_dir)
    return payload


def seuil_line(seuil: dict | None) -> str:
    if not seuil or np.isnan(seuil["seuil"]):
        return "\nSeuil `sante` non choisi (pas de val_xdomain, ou aucun crop sain).\n"
    t = seuil["test_xdomain"]
    return (
        f"\nSeuil `sante` choisi sur val_xdomain (spécificité ≥ {seuil['specificite_min']:.2f}, "
        f"température {seuil['temperature']:.3f}) : p_anormal ≥ {seuil['seuil']:.4f} ; "
        f"sur test_xdomain, rappel {t['recall']:.3f}, spécificité {t['specificite']:.3f}.\n"
    )


def log_to_mlflow(run_id: str, payload: dict, out_dir: Path) -> None:
    setup_mlflow(payload["config"])
    with mlflow.start_run(run_id=run_id):
        for split, r in payload["results"].items():
            for group, m in r.items():
                mlflow.log_metrics({f"{split}/{group}/{k}": v for k, v in m.items()})
        mlflow.log_artifacts(str(out_dir), "eval")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", help="identifiant de run MLflow (runs/<id>/best.pt)")
    g.add_argument("--checkpoint", type=Path)
    parser.add_argument("--device", default=None)
    parser.add_argument("--subset", type=int, default=0, help="nb d'images par jeu (smoke test)")
    parser.add_argument("--no-mlflow", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    ckpt = RUNS_DIR / args.run / "best.pt" if args.run else args.checkpoint
    with torch.inference_mode():
        payload = run_eval(ckpt, pick_device(args.device), args.subset)
    print(summary_table(payload["results"]))
    run_id = args.run or ckpt.parent.name
    if not args.no_mlflow and (RUNS_DIR / run_id).resolve() == ckpt.parent.resolve():
        log_to_mlflow(run_id, payload, REPORTS_DIR / run_id)


if __name__ == "__main__":
    main()
