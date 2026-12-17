"""Per capture "abnormal plant" decision, shared by the offline evaluation and the Pi
(docs/15 §4, B0, B2, B3). Parameters: `decision:` and `filtre_crops:` of edge/config.yaml.

The score of a rule is built so that the capture is abnormal iff score >= seuil, whatever
the aggregation: the temporal smoothing (edge.controller.vision_alerts) works on that score.

- max: highest p_anormal of the leaves (rule of phase 2 up to docs/15);
- k_feuilles: at least k leaves >= seuil, or a single one >= seuil_fort;
- topk_moyenne: mean of the topk highest p_anormal;
- pondere: mean of p_anormal weighted by crop area (x detection confidence when given; the
  MQTT contract carries none, so both sides weight by area only).

Needs numpy only: imported on the Pi (camera and controller services).
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

Aggregation = Literal["max", "k_feuilles", "topk_moyenne", "pondere"]
BORD_PX = 2  # a box closer than this to the image border touches it


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DecisionRule(_Cfg):
    agregation: Aggregation = "max"
    seuil: float = Field(0.6, ge=0, le=1)
    k: int = Field(2, ge=1)  # k_feuilles
    seuil_fort: float = Field(0.9, ge=0, le=1)  # k_feuilles: one leaf above is enough
    topk: int = Field(3, ge=1)  # topk_moyenne

    def score(
        self,
        p_anormal: Sequence[float],
        aire: Sequence[float] | None = None,
        conf: Sequence[float] | None = None,
    ) -> float:
        """Capture score from the leaves; NaN p_anormal (crops set aside) are ignored."""
        p = np.asarray(p_anormal, float).reshape(-1)
        keep = ~np.isnan(p)
        p = p[keep]
        if len(p) == 0:
            return 0.0
        if self.agregation == "max":
            return float(p.max())
        desc = np.sort(p)[::-1]
        if self.agregation == "k_feuilles":
            kth = float(desc[self.k - 1]) if len(desc) >= self.k else 0.0
            strong = float(desc[0]) if desc[0] >= self.seuil_fort else 0.0
            return max(kth, strong)
        if self.agregation == "topk_moyenne":
            return float(desc[: self.topk].mean())
        w = np.ones(len(keep))
        if aire is not None:
            w = w * np.asarray(aire, float).reshape(-1)
        if conf is not None:
            w = w * np.asarray(conf, float).reshape(-1)
        w = w[keep]
        return float((w * p).sum() / w.sum()) if w.sum() > 0 else float(p.mean())

    def decide(self, p_anormal, aire=None, conf=None) -> tuple[bool, float]:
        s = self.score(p_anormal, aire, conf)
        return s >= self.seuil, s


def p_anormal_of(sante: str, sante_conf: float) -> float:
    """p_anormal from a contract Detection: sante is binary (sain / anormal)."""
    return sante_conf if sante == "anormal" else 1.0 - sante_conf


def laplacian_variance(img: np.ndarray) -> float:
    """Variance of the 4-neighbour Laplacian of the grey image (sharpness, B3)."""
    g = np.asarray(img, float)
    if g.ndim == 3:
        g = g[..., :3].mean(-1)
    if min(g.shape) < 3:
        return 0.0
    lap = g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:] - 4 * g[1:-1, 1:-1]
    return float(lap.var())


class CropFilter(_Cfg):
    """Crops not worth classifying (B3): too small, blurred, or on the image border.

    A detector box is already clipped to the image, so how much of the leaf is cut off is
    unknown: `ecarter_bord` sets aside every box touching the border.
    """

    actif: bool = False
    cote_min_px: int = Field(64, ge=0)  # shortest side of the box, source pixels
    flou_min: float | None = None  # Laplacian variance of the crop, tuned on val
    ecarter_bord: bool = False

    def exploitable(self, img: np.ndarray, box, crop: np.ndarray | None = None) -> bool:
        if not self.actif:
            return True
        h, w = img.shape[:2]
        x0, y0, x1, y1 = (float(v) for v in box)
        if min(x1 - x0, y1 - y0) < self.cote_min_px:
            return False
        if self.ecarter_bord and (
            x0 <= BORD_PX or y0 <= BORD_PX or x1 >= w - BORD_PX or y1 >= h - BORD_PX
        ):
            return False
        if self.flou_min is not None:
            if crop is None:
                crop = img[int(y0) : int(y1), int(x0) : int(x1)]
            if laplacian_variance(crop) < self.flou_min:
                return False
        return True


def load_decision(path: Path) -> tuple[DecisionRule, CropFilter]:
    """`decision:` and `filtre_crops:` of a YAML file (edge/config.yaml); defaults if absent."""
    import yaml

    raw = yaml.safe_load(Path(path).read_text()) or {}
    rule = DecisionRule(**(raw.get("decision") or {}))
    return rule, CropFilter(**(raw.get("filtre_crops") or {}))


def rule_yaml(rule: DecisionRule, crop_filter: CropFilter | None = None) -> str:
    """Block to paste into edge/config.yaml."""
    import yaml

    out = {"decision": rule.model_dump()}
    if crop_filter is not None:
        out["filtre_crops"] = crop_filter.model_dump()
    return yaml.safe_dump(out, sort_keys=False, allow_unicode=True)
