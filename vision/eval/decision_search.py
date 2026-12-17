"""Choice of the per capture decision rule on the tuning set (docs/15 §4, B2, B3).

Works on stored two-stage results (vision.eval.two_stage, PlantDoc val), without inference:
for each candidate aggregation, the lowest threshold whose image false alarm rate is under
the target, and the image recall it keeps. The simplest rule reaching both targets of
docs/15 §2 wins; its block is printed for edge/config.yaml (copied by hand, the file keeps
its comments).
"""

from collections.abc import Sequence

import numpy as np

from common.decision import CropFilter, DecisionRule, laplacian_variance
from vision.datasets.dataset import read_rgb
from vision.eval.two_stage import Scene, SceneResult, abnormal_scenes, image_rates, scene_score
from vision.labeling.yolo_format import crop

FP_MAX = 0.15  # docs/15 §2
RECALL_MIN = 0.90
GRID = tuple(np.round(np.arange(0.30, 0.996, 0.01), 2))


def candidate_rules() -> list[DecisionRule]:
    """Simplest first: the order breaks ties in choose_rule."""
    return [
        DecisionRule(agregation="max"),
        *(DecisionRule(agregation="k_feuilles", k=k) for k in (2, 3)),
        *(DecisionRule(agregation="topk_moyenne", topk=k) for k in (2, 3)),
        DecisionRule(agregation="pondere"),
    ]


def best_threshold(
    scenes: Sequence[Scene], results: Sequence[SceneResult], rule: DecisionRule,
    fp_max: float = FP_MAX, grid: Sequence[float] = GRID,
) -> dict:  # fmt: skip
    """Lowest threshold with false alarms <= fp_max (highest recall); None if none."""
    gt = abnormal_scenes(scenes)
    scores = np.array([scene_score(r.leaves, rule) for r in results])
    for s in grid:
        recall, fp = image_rates(gt, scores >= s)
        if fp <= fp_max:
            return {"seuil": float(s), "recall": recall, "faux_positifs": fp}
    return {"seuil": None, "recall": float("nan"), "faux_positifs": float("nan")}


def choose_rule(
    scenes: Sequence[Scene], results: Sequence[SceneResult], fp_max: float = FP_MAX,
    recall_min: float = RECALL_MIN, candidates: Sequence[DecisionRule] | None = None,
):  # fmt: skip
    """(table of the candidates, chosen rule or None)."""
    import pandas as pd

    rows, rules = [], []
    for rule in candidates or candidate_rules():
        best = best_threshold(scenes, results, rule, fp_max)
        rows.append({"agregation": rule.agregation, "k": rule.k, "topk": rule.topk, **best})
        rules.append(rule.model_copy(update={"seuil": best["seuil"]})
                     if best["seuil"] is not None else None)  # fmt: skip
    table = pd.DataFrame(rows)
    ok = [i for i, r in enumerate(rows) if rules[i] and r["recall"] >= recall_min]
    if not ok:  # no rule reaches both targets: best recall under the false alarm target
        ok = sorted((i for i in range(len(rows)) if rules[i]), key=lambda i: -rows[i]["recall"])[:1]
    table["retenue"] = [i == (ok[0] if ok else -1) for i in range(len(rows))]
    return table, (rules[ok[0]] if ok else None)


def blur_values(scenes: Sequence[Scene], results: Sequence[SceneResult]) -> np.ndarray:
    """Laplacian variance of every detected leaf box (source pixels)."""
    out = []
    for sc, res in zip(scenes, results, strict=True):
        if not res.leaves:
            continue
        img = read_rgb(sc.path)
        out += [laplacian_variance(crop(img, lf.box, 0.0)) for lf in res.leaves]
    return np.array(out, float)


def suggest_crop_filter(
    scenes: Sequence[Scene], results: Sequence[SceneResult], percentile: float = 5,
    cote_min_px: int = 64, ecarter_bord: bool = False,
) -> CropFilter:  # fmt: skip
    """Active filter whose blur threshold is a low percentile of the val leaves (B3)."""
    v = blur_values(scenes, results)
    flou = float(np.percentile(v, percentile)) if len(v) else None
    return CropFilter(actif=True, cote_min_px=cote_min_px, flou_min=flou, ecarter_bord=ecarter_bord)
