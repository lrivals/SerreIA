"""In-domain (test) and cross-domain (test_xdomain, PlantDoc) evaluation (docs/03 §4).

The sante threshold is chosen on val_xdomain (specificity >= 0.85, on the probabilities
calibrated by runs/<run>/temperature.json when present) and applied to test_xdomain: its
recall and specificity there are the exit criterion of docs/18 V2.

Protocol P1 (docs/24 §4, vision.eval.p1): thresholds at recall 0.90 and 0.95 chosen on
val_xdomain, AUROC and specificity with intervals bootstrapped over scenes, classe F1 with the
species oracle, and the verdict, under `p1` in metrics.json and in summary.md.

Calibration (docs/22 L12): ECE and NLL of the sante and classe heads before and after the
temperatures, on every split, with a reliability diagram; classe_conf_min is chosen on
val_xdomain (highest threshold keeping 80 % of the correct classe) and measured on test_xdomain.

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

from vision.datasets.build_index import plantdoc_scene
from vision.datasets.dataset import IGNORE_INDEX, LabelSpace, load_index, stratified_subset
from vision.eval.metrics import (
    ANORMAL,
    CONF_RECALL_MIN,
    SPEC_MIN,
    Predictions,
    collect_predictions,
    compute_metrics,
    confidence_rates,
    confidence_threshold,
    confusion,
    espece_metrics,
    expected_calibration_error,
    negative_log_likelihood,
    rates_at,
    reliability_curve,
    sante_metrics,
    threshold_at_specificity,
)
from vision.eval.p1 import p1_markdown, p1_report
from vision.eval.p3 import PREDICTIONS, save_predictions
from vision.eval.temperature import CALIBRATED, read_temperatures, softmax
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


def calibrated_probs(
    pr: Predictions, head: str, temperature: float = 1.0
) -> tuple[np.ndarray, np.ndarray]:
    """(softmax(logits / T), true labels) of a head over its labelled rows."""
    y = pr.target(head)
    keep = y != IGNORE_INDEX
    return softmax(pr.logits[head][keep].astype(np.float64) / temperature), y[keep]


def calibration_report(preds: dict[str, Predictions], temperatures: dict[str, float]) -> dict:
    """{split: {head: ECE, NLL and reliability curve before / after its temperature}}."""
    out: dict = {}
    for split, pr in preds.items():
        for head in CALIBRATED:
            row: dict = {"temperature": temperatures[head]}
            for when, t in (("avant", 1.0), ("apres", temperatures[head])):
                probs, y = calibrated_probs(pr, head, t)
                if not len(y):
                    break
                row[f"ece_{when}"] = expected_calibration_error(probs, y)
                row[f"nll_{when}"] = negative_log_likelihood(probs, y)
                row[f"courbe_{when}"] = reliability_curve(probs, y)
            else:
                out.setdefault(split, {})[head] = {"n": len(y), **row}
    return out


def classe_confidence(
    val: Predictions, test: Predictions, temperature: float = 1.0,
    recall_min: float = CONF_RECALL_MIN,
) -> dict:  # fmt: skip
    """classe_conf_min (edge/controller/regles.yaml) chosen on val_xdomain, and what it keeps on
    val and test: same method as sante_threshold, on the confidence of the classe head."""

    def conf(pr: Predictions) -> tuple[np.ndarray, np.ndarray]:
        probs, y = calibrated_probs(pr, "classe", temperature)
        return probs.max(1), probs.argmax(1) == y

    choice = confidence_threshold(*conf(val), recall_min)
    seuil = choice.pop("seuil")
    return {
        "seuil": seuil,
        "temperature": temperature,
        "rappel_min": recall_min,
        "val_xdomain": choice,
        "test_xdomain": confidence_rates(*conf(test), seuil),
    }


def plot_reliability(report: dict, path: Path) -> None:
    """One panel per split and head, accuracy against confidence before and after T."""
    cells = [(s, h, r) for s, heads in report.items() for h, r in heads.items()]
    if not cells:
        return
    cols = len(CALIBRATED)
    rows = -(-len(cells) // cols)
    fig = Figure(figsize=(3.4 * cols, 3.2 * rows))
    axes = np.atleast_1d(fig.subplots(rows, cols, sharex=True, sharey=True)).ravel()
    for ax, (split, head, r) in zip(axes, cells, strict=False):
        ax.plot([0, 1], [0, 1], color="0.7", lw=1)
        for when, label, style in (("avant", "avant", "o--"), ("apres", "après", "s-")):
            c = r[f"courbe_{when}"]
            ax.plot([b["conf"] for b in c], [b["exactitude"] for b in c], style, ms=3, lw=1,
                    label=f"{label}, ECE {r[f'ece_{when}']:.3f}")  # fmt: skip
        ax.set_title(f"{head} — {split} (n = {r['n']})", fontsize=8)
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)
        ax.legend(fontsize=6)
    for ax in axes[len(cells) :]:
        ax.set_visible(False)
    fig.supxlabel("confiance", fontsize=8)
    fig.supylabel("exactitude", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=150)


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

    results, all_preds, frames = {}, {}, {}
    for split, df in splits.items():
        if split == "val_xdomain" and df.empty:  # index built before docs/18 V2
            log.warning("pas de val_xdomain dans l'index : seuil sante non choisi")
            continue
        df = df.reset_index(drop=True)
        if subset:
            # Fixed seed: every run of a smoke test sees the same crops (paired comparison, P3).
            df = stratified_subset(df, subset, 0)
        log.info("%s : %d images", split, len(df))
        frames[split] = df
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

    temperatures = read_temperatures(ckpt_path)
    calibration = calibration_report(all_preds, temperatures)
    plot_reliability(calibration, out_dir / "fiabilite.png")

    seuil = conf_min = p1 = None
    if "val_xdomain" in all_preds:
        val, test = all_preds["val_xdomain"], all_preds["test_xdomain"]
        seuil = sante_threshold(val, test, temperatures["sante"])
        conf_min = classe_confidence(val, test, temperatures["classe"])
        log.info("seuil sante %s ; classe_conf_min %s", seuil, conf_min)
        scenes = {k: frames[k]["path"].astype(str).map(plantdoc_scene) for k in XDOMAIN_SPLITS}
        p1 = p1_report(val, test, *scenes.values(), temperatures, labels, restrict)
        log.info("P1 : %s %s", p1["verdict"], p1["raisons"])
        save_predictions(
            out_dir / PREDICTIONS,
            all_preds,
            {k: frames[k]["path"].astype(str).tolist() for k in XDOMAIN_SPLITS},
            list(labels.classes),
            restrict,
        )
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
        "classe_conf_min": conf_min,
        "calibration": calibration,
        "p1": p1,
        "config": cfg,
        "taxonomy_version": labels.taxonomy_version,
        "classes_communes_plantdoc": restrict,
        "results": results,
    }
    (out_dir / "metrics.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    (out_dir / "summary.md").write_text(
        f"# Évaluation `{run_name}`\n\n{summary_table(results)}\n"
        f"Classes `classe` sur test_xdomain : {len(restrict)} classes communes avec PlantDoc.\n"
        + seuil_line(seuil)
        + conf_min_line(conf_min)
        + calibration_table(calibration)
        + p1_markdown(p1),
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


def conf_min_line(choice: dict | None) -> str:
    if not choice or np.isnan(choice["seuil"]):
        return "\n`classe_conf_min` non choisi (pas de val_xdomain, ou aucune classe correcte).\n"
    t = choice["test_xdomain"]
    return (
        f"\n`classe_conf_min` choisi sur val_xdomain (garde {choice['rappel_min']:.0%} des classes "
        f"correctes, température {choice['temperature']:.3f}) : {choice['seuil']:.3f} ; sur "
        f"test_xdomain, exactitude {t['exactitude']:.3f} sur les {t['couverture']:.0%} de crops "
        f"gardés. À reporter dans `edge/controller/regles.yaml`.\n"
    )


def calibration_table(report: dict) -> str:
    lines = [
        "\n## Calibration\n",
        "| jeu | tête | n | T | ECE avant | ECE après | NLL avant | NLL après |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for split, heads in report.items():
        for head, r in heads.items():
            lines.append(
                f"| {split} | {head} | {r['n']} | {r['temperature']:.3f} | {r['ece_avant']:.3f} "
                f"| {r['ece_apres']:.3f} | {r['nll_avant']:.3f} | {r['nll_apres']:.3f} |"
            )
    return "\n".join(lines) + "\n"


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
