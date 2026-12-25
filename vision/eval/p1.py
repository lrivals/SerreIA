"""Protocol P1 of docs/24 §4: out of domain threshold and calibration of the retained classifier.

Thresholds are chosen on val_xdomain at a required recall of anormal (0.90 and 0.95), on the
p_anormal calibrated by the sante temperature, then applied once to test_xdomain. The
confidence intervals are percentile bootstraps over PlantDoc scenes (crops of a scene move
together). The verdict is fixed before the measure (docs/24 P1):

- ARRÊT when the upper bound of the AUROC interval on test_xdomain is under 0.90;
- SUCCÈS when, at the threshold chosen for recall 0.90, test_xdomain gives a specificity
  >= 0.70 and a recall not significantly under 0.90 (upper bound of its interval >= 0.90: a
  threshold set on val_xdomain gives a test recall around 0.90, under it one time in two), and
  the ECE of sante after temperature is <= 0.08;
- ÉCHEC otherwise, with the criteria that were missed;
- NON MESURÉ when the AUROC cannot be measured (a single sante class in test_xdomain).

Annex: F1 of the classe head (micro, and macro over the classes with at least 20 crops), with
and without the species oracle (classe logits of other species masked, docs/14 §7 point 8).

Called by vision.eval.cross_domain_eval, which writes the result under `p1` in metrics.json.
"""

import math
from collections.abc import Callable, Collection, Sequence

import numpy as np
import pandas as pd
from sklearn.metrics import f1_score, roc_auc_score

from vision.datasets.dataset import IGNORE_INDEX, LabelSpace
from vision.eval.metrics import (
    ANORMAL,
    Predictions,
    expected_calibration_error,
    negative_log_likelihood,
    rates_at,
)
from vision.eval.temperature import softmax

RECALLS = (0.90, 0.95)
N_BOOT = 1000
MIN_CROPS = 20  # classes kept in the macro F1 of classe
# Criteria fixed before the measure (docs/24 P1).
RECALL_CIBLE = 0.90
SPEC_SUCCES = 0.70
ECE_SUCCES = 0.08
AUROC_ARRET = 0.90


def threshold_at_recall(p_anormal: np.ndarray, y: np.ndarray, recall_min: float) -> float:
    """Highest threshold s on p_anormal (anormal when p >= s) whose recall of anormal on y is
    >= recall_min: the best specificity under that constraint. nan without an anormal row."""
    ab = np.sort(np.asarray(p_anormal, float)[np.asarray(y) == ANORMAL])[::-1]
    if not len(ab):
        return float("nan")
    k = max(1, math.ceil(recall_min * len(ab) - 1e-9))  # anormal rows that must reach s
    return float(ab[k - 1])


def classe_especes(labels: LabelSpace) -> np.ndarray:
    """Index in labels.especes of the species of each classe (`<espece>/<etat>/<nom>`)."""
    return np.array([labels.especes.index(c.split("/", 1)[0]) for c in labels.classes])


def oracle_logits(classe: np.ndarray, espece: np.ndarray, cls_esp: np.ndarray) -> np.ndarray:
    """classe logits with the classes of another species than the true one set to -inf. A row
    whose species has no classe keeps its logits."""
    other = cls_esp[None, :] != np.asarray(espece)[:, None]
    other[other.all(1)] = False
    return np.where(other, -np.inf, classe)


def classe_f1(pred: np.ndarray, y: np.ndarray, min_crops: int = MIN_CROPS) -> dict[str, float]:
    """Micro F1 (the accuracy: one label per crop) and macro F1 over the classes of y with at
    least min_crops rows."""
    counts = pd.Series(y).value_counts()
    big = sorted(counts.index[counts >= min_crops])
    macro = (
        float(f1_score(y, pred, labels=big, average="macro", zero_division=0))
        if big
        else float("nan")
    )
    return {
        "f1_micro": float((pred == y).mean()) if len(y) else float("nan"),
        "f1_macro": macro,
        "n": float(len(y)),
        "classes_macro": float(len(big)),
    }


def _members(groups: Sequence) -> list[np.ndarray]:
    """Row indices of each group."""
    codes, uniques = pd.factorize(pd.Series(list(groups)), sort=True)
    order = np.argsort(codes, kind="stable")
    starts = np.searchsorted(codes[order], np.arange(len(uniques) + 1))
    return [order[starts[g] : starts[g + 1]] for g in range(len(uniques))]


def scene_bootstrap(
    stat: Callable[..., float], *group_sets: Sequence, n_boot: int = N_BOOT,
    alpha: float = 0.05, seed: int = 0,
) -> tuple[float, float, float]:  # fmt: skip
    """(value on all rows, low, high): percentile interval of stat(rows, ...) over n_boot draws
    of whole groups with replacement, one row index array per group set (each set is drawn on
    its own: val_xdomain and test_xdomain for a threshold chosen on one and measured on the
    other). Draws where stat is nan (one class missing) are dropped."""
    members = [_members(g) for g in group_sets]
    point = float(stat(*(np.arange(len(g)) for g in group_sets)))
    if any(not m for m in members):
        return point, float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    draws = np.empty(n_boot)
    for b in range(n_boot):
        idx = [np.concatenate([m[g] for g in rng.integers(0, len(m), len(m))]) for m in members]
        draws[b] = stat(*idx)
    draws = draws[~np.isnan(draws)]
    if not len(draws):
        return point, float("nan"), float("nan")
    lo, hi = np.quantile(draws, [alpha / 2, 1 - alpha / 2])
    return point, float(lo), float(hi)


def _auroc(p: np.ndarray, y: np.ndarray) -> float:
    return float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else float("nan")


def _ci(t: tuple[float, float, float]) -> dict[str, float]:
    return dict(zip(("valeur", "bas", "haut"), t, strict=True))


def _classe_rows(
    pr: Predictions, labels: LabelSpace, restrict: Collection[str] | None
) -> np.ndarray:
    y = pr.target("classe")
    keep = y != IGNORE_INDEX
    if restrict is not None:
        keep &= np.isin(y, [labels.classes.index(c) for c in restrict if c in labels.classes])
    return keep


def classe_oracle(
    pr: Predictions, labels: LabelSpace, restrict: Collection[str] | None = None,
    min_crops: int = MIN_CROPS,
) -> dict[str, dict[str, float]]:  # fmt: skip
    """F1 of classe on the labelled rows (common classes only when restrict is given), from
    the model's argmax and with the species oracle."""
    keep = _classe_rows(pr, labels, restrict)
    y = pr.target("classe")[keep]
    logits = pr.logits["classe"][keep]
    oracle = oracle_logits(logits, pr.target("espece")[keep], classe_especes(labels))
    return {
        "modele": classe_f1(logits.argmax(1), y, min_crops),
        "espece_oracle": classe_f1(oracle.argmax(1), y, min_crops),
    }


def verdict(report: dict) -> tuple[str, list[str]]:
    """(NON MESURÉ | ARRÊT | SUCCÈS | ÉCHEC, reasons) from the test_xdomain figures of p1_report."""
    hi = report["auroc"]["haut"]
    if math.isnan(hi):
        return "NON MESURÉ", ["AUROC non mesurable sur test_xdomain (une seule classe sante)"]
    if hi < AUROC_ARRET:
        return "ARRÊT", [f"borne haute de l'IC de l'AUROC {hi:.3f} < {AUROC_ARRET:.2f}"]
    at = report["seuils"][f"{RECALL_CIBLE:.2f}"]["test_xdomain"]
    ece = report["ece_sante"]["apres"]
    missed = []
    rec_hi = report["seuils"][f"{RECALL_CIBLE:.2f}"]["rappel_ic"]["haut"]
    if not rec_hi >= RECALL_CIBLE:
        missed.append(
            f"rappel {at['recall']:.3f}, borne haute de son IC {rec_hi:.3f} < {RECALL_CIBLE:.2f}"
        )
    if not at["specificite"] >= SPEC_SUCCES:
        missed.append(f"spécificité {at['specificite']:.3f} < {SPEC_SUCCES:.2f}")
    if not ece <= ECE_SUCCES:
        missed.append(f"ECE sante après température {ece:.3f} > {ECE_SUCCES:.2f}")
    return ("ÉCHEC", missed) if missed else ("SUCCÈS", [])


def p1_report(
    val: Predictions, test: Predictions, val_scenes: Sequence, test_scenes: Sequence,
    temperatures: dict[str, float], labels: LabelSpace, restrict: Collection[str] | None = None,
    n_boot: int = N_BOOT, seed: int = 0,
) -> dict:  # fmt: skip
    """Figures and verdict of P1. val and test are the predictions on val_xdomain and
    test_xdomain, val_scenes and test_scenes the PlantDoc scene of each of their rows.

    The intervals of the recall and specificity at a threshold cover the whole procedure: each
    draw resamples the scenes of both splits and chooses the threshold again on val_xdomain."""
    t = temperatures["sante"]

    def p_anormal(pr: Predictions) -> np.ndarray:
        return softmax(pr.logits["sante"].astype(np.float64) / t)[:, ANORMAL]

    pv, yv = p_anormal(val), val.target("sante")
    pt, yt = p_anormal(test), test.target("sante")
    # The AUROC is taken on the logit margin, monotonic in p_anormal at any temperature but
    # without its saturation at 1.0 (ties) on large logits.
    margin = test.logits["sante"][:, ANORMAL] - test.logits["sante"][:, 1 - ANORMAL]
    scenes, vscenes = list(test_scenes), list(val_scenes)
    for name, sc, y in (("test_xdomain", scenes, yt), ("val_xdomain", vscenes, yv)):
        if len(sc) != len(y):
            raise ValueError(f"{len(sc)} scènes pour {len(y)} crops de {name}")

    seuils = {}
    for r in RECALLS:
        s = threshold_at_recall(pv, yv, r)

        def procedure(iv, it, r=r, k="recall"):
            seuil = threshold_at_recall(pv[iv], yv[iv], r)
            if math.isnan(seuil):  # no anormal row drawn: no threshold, the draw is dropped
                return float("nan")
            return rates_at(pt[it], yt[it], seuil)[k]

        spec, rec = (
            scene_bootstrap(
                lambda iv, it, k=k: procedure(iv, it, k=k),
                vscenes,
                scenes,
                n_boot=n_boot,
                seed=seed,
            )  # fmt: skip
            for k in ("specificite", "recall")
        )
        seuils[f"{r:.2f}"] = {
            "rappel_min": r,
            "seuil": s,
            "val_xdomain": rates_at(pv, yv, s),
            "test_xdomain": rates_at(pt, yt, s),
            "specificite_ic": _ci(spec),
            "rappel_ic": _ci(rec),
        }
    probs_avant = softmax(test.logits["sante"].astype(np.float64))
    probs_apres = softmax(test.logits["sante"].astype(np.float64) / t)
    report = {
        "temperature_sante": t,
        "n": {"val_xdomain": len(yv), "test_xdomain": len(yt), "scenes_test": len(set(scenes))},
        "seuils": seuils,
        # The AUROC does not depend on the temperature.
        "auroc": _ci(
            scene_bootstrap(lambda i: _auroc(margin[i], yt[i]), scenes, n_boot=n_boot, seed=seed)
        ),
        "ece_sante": {
            "avant": expected_calibration_error(probs_avant, yt),
            "apres": expected_calibration_error(probs_apres, yt),
        },
        "nll_sante": {
            "avant": negative_log_likelihood(probs_avant, yt),
            "apres": negative_log_likelihood(probs_apres, yt),
        },
        "classe": classe_oracle(test, labels, restrict),
    }
    report["verdict"], report["raisons"] = verdict(report)
    return report


def _f(v: float) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.3f}"


def p1_markdown(report: dict | None) -> str:
    if not report:
        return "\n## Protocole P1\n\nNon mesuré : pas de val_xdomain dans l'index.\n"
    n = report["n"]
    lines = [
        "\n## Protocole P1 (docs/24 §4)\n",
        f"Seuils choisis sur val_xdomain ({n['val_xdomain']} crops), appliqués une fois à "
        f"test_xdomain ({n['test_xdomain']} crops, {n['scenes_test']} scènes) ; température "
        f"`sante` {report['temperature_sante']:.3f}. IC à 95 % par bootstrap sur les scènes.\n",
        "| rappel visé | seuil p_anormal | rappel val | spéc. val | rappel test | spéc. test "
        "| IC spéc. test |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in report["seuils"].values():
        v, t, ci = r["val_xdomain"], r["test_xdomain"], r["specificite_ic"]
        lines.append(
            f"| {r['rappel_min']:.2f} | {_f(r['seuil'])} | {_f(v['recall'])} "
            f"| {_f(v['specificite'])} | {_f(t['recall'])} | {_f(t['specificite'])} "
            f"| [{_f(ci['bas'])} ; {_f(ci['haut'])}] |"
        )
    a, e, nll = report["auroc"], report["ece_sante"], report["nll_sante"]
    lines += [
        "",
        f"AUROC `sante` sur test_xdomain : {_f(a['valeur'])} [{_f(a['bas'])} ; {_f(a['haut'])}]. "
        f"ECE `sante` : {_f(e['avant'])} avant, {_f(e['apres'])} après température ; "
        f"NLL : {_f(nll['avant'])} avant, {_f(nll['apres'])} après.",
        "",
        "| `classe` sur test_xdomain | n | F1 micro | F1 macro (classes ≥ 20 crops) |",
        "|---|---|---|---|",
    ]
    for name, label in (("modele", "modèle"), ("espece_oracle", "espèce oracle")):
        c = report["classe"][name]
        lines.append(
            f"| {label} | {int(c['n'])} | {_f(c['f1_micro'])} | {_f(c['f1_macro'])} "
            f"({int(c['classes_macro'])} classes) |"
        )
    raisons = f" : {' ; '.join(report['raisons'])}" if report["raisons"] else ""
    lines += ["", f"**Verdict P1 : {report['verdict']}**{raisons}.", ""]
    return "\n".join(lines)
