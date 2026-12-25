"""Protocol P7 of docs/24 §4: `classe_conf_min` chosen for the precision of the actions.

`classe_conf_min` (edge/controller/regles.yaml) gates the "classification → action" rules of
edge/controller/vision_rules.py. cross_domain_eval chose 0.173 as the highest threshold that
keeps 80 % of the correct classes, a coverage rule: on test_xdomain only 31 % of the kept
classes are right. P7 judges a threshold on what the controller would act on instead.

A crop is **actionable** at a threshold s when, as on the edge: the calibrated confidence of
classe (softmax of the logits divided by the classe temperature) is >= s, the predicted species
is the true one (the declared species of the plant; otherwise the controller only raises an
"incohérence espèce" warning) and the predicted classe is not a `sain` one (a `sain` classe
triggers no action). On the crops labelled with a classe shared with training:

- precision: share of the actionable crops whose classe is right (a wrong one is a wrong
  action: misting, HR lowered, plant isolated);
- coverage: share of the crops with a non `sain` classe that are actionable with the right
  classe;
- false actions on healthy crops: share of the crops with a `sain` classe that are actionable.

The threshold is chosen on val_xdomain (the lowest one whose precision is >= 0.80 over at
least 20 actionable crops: the most coverage under that constraint), then measured once on
test_xdomain, where 0.173 (the P1 choice) and 0.6 (the current value) are also measured. The
verdict is fixed before the measure (docs/24 P7):

- ÉCHEC when no threshold reaches the precision on val_xdomain (test_xdomain is still
  measured at the two reference thresholds, which choose nothing);
- SUCCÈS when, at the chosen threshold, the test_xdomain precision is not significantly
  under 0.80 (upper bound of its interval >= 0.80) and the coverage is >= 0.10;
- ÉCHEC otherwise, with the criteria that were missed;
- NON MESURÉ without an actionable crop on val_xdomain.

The single captures are scored: the controller also asks for 3 consecutive captures with the
same classe (`vision.confirmations`), which PlantDoc cannot measure (one photo per scene).
Gap found after the measure (docs/24 P7): the controller tells sain from abnormal by the
sante head, not by the predicted classe, and keeps per emplacement the most abnormal
detection (`vision_rules._rank`). The definition above was fixed first and is kept.

    python -m vision.eval.p7 --run <id> [--device cpu] [--subset N]

writes reports/<id>/p7.json and p7.md; it does not touch the files of cross_domain_eval.
"""

import argparse
import json
import logging
import math
from collections.abc import Collection, Sequence
from pathlib import Path

import numpy as np

from vision.datasets.dataset import LabelSpace
from vision.eval.metrics import Predictions
from vision.eval.p1 import N_BOOT, _ci, _classe_rows, _f, scene_bootstrap
from vision.eval.temperature import softmax

log = logging.getLogger(__name__)

# Criteria fixed before the measure (docs/24 P7).
PRECISION_CIBLE = 0.80
COUVERTURE_MIN = 0.10
MIN_GARDES = 20  # actionable crops a threshold must keep on val_xdomain to be chosen
REFERENCES = {"p1": 0.173, "actuel": 0.6}


def classe_sain(labels: LabelSpace) -> np.ndarray:
    """True for each classe whose state (`<espece>/<etat>/<nom>`) is `sain`."""
    return np.array([c.split("/")[1] == "sain" for c in labels.classes])


def crop_table(
    pr: Predictions, labels: LabelSpace, temperature: float,
    restrict: Collection[str] | None = None,
) -> dict[str, np.ndarray]:  # fmt: skip
    """Per labelled crop (classe shared with training when restrict is given): the calibrated
    classe confidence `conf`, `action` (right species, non sain classe predicted), `correct`
    (classe right) and `malade` (true classe non sain)."""
    keep = _classe_rows(pr, labels, restrict)
    y = pr.target("classe")[keep]
    probs = softmax(pr.logits["classe"][keep].astype(np.float64) / temperature)
    pred = probs.argmax(1)
    sain = classe_sain(labels)
    espece_ok = pr.logits["espece"][keep].argmax(1) == pr.target("espece")[keep]
    return {
        "conf": probs.max(1),
        "action": espece_ok & ~sain[pred],
        "correct": pred == y,
        "malade": ~sain[y],
    }


def rates(t: dict[str, np.ndarray], seuil: float, rows: np.ndarray | None = None) -> dict:
    """Precision, coverage and false actions on healthy crops at threshold seuil (nan where
    the denominator is empty), over rows (all crops by default)."""
    if rows is None:
        rows = np.arange(len(t["conf"]))
    conf, action, correct, malade = (t[k][rows] for k in ("conf", "action", "correct", "malade"))
    kept = action & (conf >= seuil)
    n_kept, n_malade, n_sain = int(kept.sum()), int(malade.sum()), int((~malade).sum())
    return {
        "precision": float(correct[kept].mean()) if n_kept else float("nan"),
        "couverture": float((kept & correct).sum() / n_malade) if n_malade else float("nan"),
        "fausses_actions_sains": float((kept & ~malade).sum() / n_sain) if n_sain else float("nan"),
        "gardes": n_kept,
        "n": len(conf),
    }


def threshold_at_precision(
    conf: np.ndarray, action: np.ndarray, correct: np.ndarray,
    precision_min: float = PRECISION_CIBLE, min_kept: int = MIN_GARDES,
) -> float:  # fmt: skip
    """Lowest threshold s on conf (actionable when conf >= s) whose precision over the
    actionable rows is >= precision_min with at least min_kept of them: the most coverage
    under that constraint. nan when no threshold qualifies."""
    c = np.asarray(conf, float)[np.asarray(action, bool)]
    ok = np.asarray(correct, bool)[np.asarray(action, bool)]
    if not len(c):
        return float("nan")
    order = np.argsort(-c, kind="stable")
    c, ok = c[order], ok[order]
    # Thresholds at each distinct confidence: ties are kept together.
    last = np.r_[np.nonzero(np.diff(c))[0], len(c) - 1]
    kept = last + 1
    prec = np.cumsum(ok)[last] / kept
    valid = (prec >= precision_min - 1e-12) & (kept >= min_kept)
    if not valid.any():
        return float("nan")
    return float(c[last[np.nonzero(valid)[0][-1]]])


def verdict(report: dict) -> tuple[str, list[str]]:
    """(NON MESURÉ | ÉCHEC | SUCCÈS, reasons) from the figures of p7_report."""
    if report["n_actionnables_val"] == 0:
        return "NON MESURÉ", ["aucun crop actionnable sur val_xdomain"]
    choix = report["choix"]
    if math.isnan(choix["seuil"]):
        return "ÉCHEC", [
            f"aucun seuil n'atteint une précision de {PRECISION_CIBLE:.2f} sur val_xdomain "
            f"(avec au moins {MIN_GARDES} crops actionnables)"
        ]
    t, hi = choix["test_xdomain"], choix["precision_ic"]["haut"]
    missed = []
    if math.isnan(hi):
        missed.append("IC de la précision non mesurable (aucun tirage avec un seuil)")
    elif not hi >= PRECISION_CIBLE:
        missed.append(
            f"précision {t['precision']:.3f}, borne haute de son IC {hi:.3f} < "
            f"{PRECISION_CIBLE:.2f}"
        )
    if not t["couverture"] >= COUVERTURE_MIN:
        missed.append(f"couverture {t['couverture']:.3f} < {COUVERTURE_MIN:.2f}")
    return ("ÉCHEC", missed) if missed else ("SUCCÈS", [])


def p7_report(
    val: Predictions, test: Predictions, val_scenes: Sequence, test_scenes: Sequence,
    temperature: float, labels: LabelSpace, restrict: Collection[str] | None = None,
    references: dict[str, float] | None = None, n_boot: int = N_BOOT, seed: int = 0,
) -> dict:  # fmt: skip
    """Figures and verdict of P7. val and test are the predictions on val_xdomain and
    test_xdomain, val_scenes and test_scenes the PlantDoc scene of each of their rows,
    temperature the one of the classe head.

    The interval of the precision at the chosen threshold covers the whole procedure: each draw
    resamples the scenes of both splits and chooses the threshold again on val_xdomain."""
    references = REFERENCES if references is None else references
    vscenes, tscenes = np.asarray(list(val_scenes)), np.asarray(list(test_scenes))
    for name, sc, pr in (("val_xdomain", vscenes, val), ("test_xdomain", tscenes, test)):
        if len(sc) != len(pr.targets):
            raise ValueError(f"{len(sc)} scènes pour {len(pr.targets)} crops de {name}")
    vscenes = vscenes[_classe_rows(val, labels, restrict)]
    tscenes = tscenes[_classe_rows(test, labels, restrict)]
    tv = crop_table(val, labels, temperature, restrict)
    tt = crop_table(test, labels, temperature, restrict)

    def choose(rows: np.ndarray) -> float:
        return threshold_at_precision(tv["conf"][rows], tv["action"][rows], tv["correct"][rows])

    def boot(stat) -> dict[str, float]:
        return _ci(scene_bootstrap(stat, vscenes, tscenes, n_boot=n_boot, seed=seed))

    def at_choice(iv: np.ndarray, it: np.ndarray, key: str) -> float:
        s = choose(iv)
        return float("nan") if math.isnan(s) else rates(tt, s, it)[key]

    seuil = choose(np.arange(len(tv["conf"])))
    choix: dict = {"seuil": seuil, "val_xdomain": None}
    if not math.isnan(seuil):
        choix["val_xdomain"] = rates(tv, seuil)
        choix["test_xdomain"] = rates(tt, seuil)
        choix["precision_ic"] = boot(lambda iv, it: at_choice(iv, it, "precision"))
        choix["couverture_ic"] = boot(lambda iv, it: at_choice(iv, it, "couverture"))
    refs = {}
    for name, s in references.items():
        refs[name] = {
            "seuil": s,
            "val_xdomain": rates(tv, s),
            "test_xdomain": rates(tt, s),
            "precision_ic": boot(lambda iv, it, s=s: rates(tt, s, it)["precision"]),
        }
    report = {
        "temperature_classe": temperature,
        "criteres": {
            "precision_cible": PRECISION_CIBLE,
            "couverture_min": COUVERTURE_MIN,
            "min_gardes": MIN_GARDES,
        },
        "n": {
            "val_xdomain": len(tv["conf"]),
            "test_xdomain": len(tt["conf"]),
            "scenes_test": len(set(tscenes.tolist())),
        },
        "n_actionnables_val": int(tv["action"].sum()),
        "choix": choix,
        "references": refs,
    }
    report["verdict"], report["raisons"] = verdict(report)
    return report


def p7_markdown(report: dict) -> str:
    n, c = report["n"], report["choix"]
    lines = [
        "# Protocole P7 (docs/24 §4) : `classe_conf_min` et précision des actions\n",
        f"Seuil choisi sur val_xdomain ({n['val_xdomain']} crops étiquetés `classe`), mesuré une "
        f"fois sur test_xdomain ({n['test_xdomain']} crops, {n['scenes_test']} scènes) ; "
        f"température `classe` {report['temperature_classe']:.3f}. Un crop est actionnable si "
        "sa confiance `classe` atteint le seuil, l'espèce prédite est la vraie et la classe "
        "prédite n'est pas `sain`. Capture unique (sans les 3 confirmations du contrôleur). "
        "IC à 95 % par bootstrap sur les scènes.\n",
        "| seuil | jeu | précision [IC 95 %] | couverture | fausses actions (sains) | gardés |",
        "|---|---|---|---|---|---|",
    ]

    def row(label: str, s: float, split: str, r: dict, ci: dict | None) -> str:
        ic = f" [{_f(ci['bas'])} ; {_f(ci['haut'])}]" if ci else ""
        return (
            f"| {label} {_f(s)} | {split} | {_f(r['precision'])}{ic} | {_f(r['couverture'])} "
            f"| {_f(r['fausses_actions_sains'])} | {r['gardes']} |"
        )

    if c["val_xdomain"] is not None:
        lines.append(row("choisi", c["seuil"], "val", c["val_xdomain"], None))
        lines.append(row("choisi", c["seuil"], "test", c["test_xdomain"], c["precision_ic"]))
    else:
        lines.append(f"| choisi — | val | aucun seuil à {PRECISION_CIBLE:.2f} | | | |")
    for name, r in report["references"].items():
        label = {"p1": "P1", "actuel": "actuel"}.get(name, name)
        lines.append(row(label, r["seuil"], "val", r["val_xdomain"], None))
        lines.append(row(label, r["seuil"], "test", r["test_xdomain"], r["precision_ic"]))
    raisons = f" : {' ; '.join(report['raisons'])}" if report["raisons"] else ""
    lines += ["", f"**Verdict P7 : {report['verdict']}**{raisons}.", ""]
    return "\n".join(lines)


def run(ckpt_path: Path, device, subset: int = 0, out_dir: Path | None = None) -> dict:
    # Heavy imports here: the functions above only need numpy (tests on synthetic logits).
    from vision.datasets.build_index import plantdoc_scene
    from vision.datasets.dataset import load_index, stratified_subset
    from vision.eval.cross_domain_eval import REPORTS_DIR, XDOMAIN_SPLITS, common_classes
    from vision.eval.metrics import collect_predictions
    from vision.eval.temperature import read_temperatures
    from vision.train.config import resolve
    from vision.train.train_classifier import load_checkpoint, make_loader

    model, labels, cfg = load_checkpoint(ckpt_path, device)
    full = load_index(resolve(cfg["data"]["index"]))
    restrict = common_classes(full, cfg, labels)
    preds, scenes = {}, {}
    for split in XDOMAIN_SPLITS:
        df = full[full["split"] == split].reset_index(drop=True)
        if df.empty:
            raise SystemExit(f"pas de {split} dans l'index : P7 non mesurable")
        if subset:
            df = stratified_subset(df, subset, cfg["seed"])
        log.info("%s : %d crops", split, len(df))
        preds[split] = collect_predictions(model, make_loader(df, labels, cfg, train=False), device)
        scenes[split] = df["path"].astype(str).map(plantdoc_scene).tolist()
    t = read_temperatures(ckpt_path)["classe"]
    report = p7_report(
        preds["val_xdomain"], preds["test_xdomain"], scenes["val_xdomain"],
        scenes["test_xdomain"], t, labels, restrict,
    )  # fmt: skip
    report["checkpoint"] = str(ckpt_path)
    out_dir = out_dir or REPORTS_DIR / ckpt_path.parent.name
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "p7.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    (out_dir / "p7.md").write_text(p7_markdown(report), encoding="utf-8")
    log.info("P7 : %s %s ; rapport dans %s", report["verdict"], report["raisons"], out_dir)
    return report


def main() -> None:
    import torch

    from vision.train.train_classifier import RUNS_DIR, pick_device

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", help="identifiant de run (runs/<id>/best.pt)")
    g.add_argument("--checkpoint", type=Path)
    parser.add_argument("--device", default=None)
    parser.add_argument("--subset", type=int, default=0, help="nb de crops par jeu (smoke test)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ckpt = RUNS_DIR / args.run / "best.pt" if args.run else args.checkpoint
    with torch.inference_mode():
        report = run(ckpt, pick_device(args.device), args.subset)
    print(p7_markdown(report))


if __name__ == "__main__":
    main()
