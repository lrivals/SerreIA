"""Two-stage pipeline: YOLO leaves -> crops -> phase 1 classifier (docs/04 §1, §3).

python -m vision.eval.two_stage --detector runs/<yolo_run>/best.pt --classifier <clf_run>
    [--split test|val] [--oracle-boxes] [--margin 0.1] [--agregation max --seuil 0.6]
    [--limit 50] [--device cpu]

End-to-end evaluation on annotated scenes, today PlantDoc TEST (VOC labels -> sante through
the taxonomy), later greenhouse images: leaf recall (IoU >= 0.5), sante of the matched
leaves, and per image "abnormal plant" recall and false alarms. The per capture decision is
the shared rule of common.decision (`decision:` of edge/config.yaml, the same as on the Pi).

docs/15: `--oracle-boxes` classifies the ground truth boxes instead of the detections (A3);
the report adds the leaf specificity, a sweep of the decision threshold and bootstrap
confidence intervals of the image metrics (A4). PlantDoc `val` (the PlantDoc part of
data/yolo/val, original VOC labels) is the tuning set of the decision rule (B2).
Writes reports/<clf_run>/two_stage_<split>.json and an example sheet.
"""

import argparse
import json
import logging
import math
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import numpy as np
import torch

from common.decision import CropFilter, DecisionRule, load_decision
from edge.vision.classifier import head_temperatures
from vision.datasets.augment import build_transform
from vision.datasets.batch_augment import BatchAugment
from vision.datasets.build_index import DATA_DIR
from vision.datasets.dataset import HEADS, read_rgb
from vision.datasets.prepare import voc_boxes
from vision.datasets.taxonomy import load_taxonomy
from vision.eval.cross_domain_eval import REPORTS_DIR
from vision.labeling.yolo_format import box_iou, crop
from vision.train.train_classifier import RUNS_DIR, load_checkpoint, pick_device

log = logging.getLogger(__name__)

IOU_MATCH = 0.5
NON_CLASSE = "non_classe"  # leaf set aside by the crop filter (B3)
EDGE_CONFIG = Path(__file__).resolve().parents[2] / "edge" / "config.yaml"
SEUILS = tuple(np.round(np.arange(0.30, 0.951, 0.05), 2))  # sweep of A4
Detector = Callable[[np.ndarray], tuple[np.ndarray, np.ndarray]]  # RGB -> (boxes, conf)
Classifier = Callable[[list[np.ndarray]], list[dict]]  # crops -> per-crop head outputs


@dataclass
class Leaf:
    box: tuple[float, float, float, float]
    conf: float
    espece: str
    sante: str
    p_anormal: float
    classe: str
    classe_conf: float
    exploitable: bool = True


@dataclass
class SceneResult:
    leaves: list[Leaf] = field(default_factory=list)
    plante_anormale: bool = False
    p_anormal_max: float = 0.0
    score: float = 0.0  # capture score of the decision rule


class YoloDetector:
    """Leaves (class `feuille`) of an Ultralytics model, boxes in pixels."""

    def __init__(self, weights: Path, conf: float = 0.25, imgsz: int = 640, device=None):
        from ultralytics import YOLO

        self.model, self.conf, self.imgsz, self.device = YOLO(str(weights)), conf, imgsz, device

    def __call__(self, img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        res = self.model.predict(
            img[..., ::-1], conf=self.conf, imgsz=self.imgsz, device=self.device, verbose=False
        )[0]
        keep = (res.boxes.cls == 0).cpu().numpy()  # feuille
        return res.boxes.xyxy.cpu().numpy()[keep], res.boxes.conf.cpu().numpy()[keep]


class CropClassifier:
    """Phase 1 multi-head classifier applied to crops (same eval transform as phase 1).

    temperature: per head divisor of the logits, a bare number for sante only
    (vision.eval.temperature); default: the `temperature.json` next to the checkpoint, 1
    without it.
    """

    def __init__(
        self,
        ckpt: Path,
        device: torch.device,
        batch: int = 64,
        temperature: float | dict[str, float] | None = None,
    ):
        from vision.eval.temperature import read_temperatures

        self.model, self.labels, cfg = load_checkpoint(ckpt, device)
        self.tf = build_transform("eval", cfg["data"]["size"])
        self.norm = BatchAugment("eval").to(device)
        self.device, self.batch = device, batch
        self.i_anormal = self.labels.sante.index("anormal")
        self.temperature = read_temperatures(ckpt) if temperature is None else temperature

    @torch.no_grad()
    def logits(self, crops: list[np.ndarray]) -> dict[str, np.ndarray]:
        """Raw logits per head, (n, k) each."""
        out: dict[str, list] = {h: [] for h in HEADS}
        for i in range(0, len(crops), self.batch):
            x = torch.stack([self.tf(image=c)["image"] for c in crops[i : i + self.batch]])
            for h, z in zip(HEADS, self.model(self.norm(x.to(self.device))), strict=True):
                out[h].append(z.float().cpu().numpy())
        k = {h: len(self.labels.vocab(h)) for h in HEADS}
        return {h: np.concatenate(v) if v else np.zeros((0, k[h])) for h, v in out.items()}

    def __call__(self, crops: list[np.ndarray]) -> list[dict]:
        t = head_temperatures(self.temperature)  # may be replaced after the construction
        z = self.logits(crops)
        probs = {h: torch.softmax(torch.from_numpy(z[h] / t[h]), 1).numpy() for h in HEADS}
        out = []
        for j in range(len(crops)):
            row = {h: self.labels.vocab(h)[int(probs[h][j].argmax())] for h in HEADS}
            row["p_anormal"] = float(probs["sante"][j, self.i_anormal])
            row["classe_conf"] = float(probs["classe"][j].max())
            out.append(row)
        return out


def _area(box) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def scene_score(leaves: Sequence[Leaf], rule: DecisionRule) -> float:
    """Capture score of the shared rule, leaves weighted by their area (as on the Pi)."""
    return rule.score([lf.p_anormal for lf in leaves], [_area(lf.box) for lf in leaves])


def scene_result(leaves: list[Leaf], rule: DecisionRule) -> SceneResult:
    p = [lf.p_anormal for lf in leaves if lf.exploitable]
    s = scene_score(leaves, rule)
    return SceneResult(leaves, s >= rule.seuil, max(p, default=0.0), s)


class TwoStagePipeline:
    def __init__(
        self, detector: Detector | None, classifier: Classifier, margin: float = 0.1,
        rule: DecisionRule | None = None, crop_filter: CropFilter | None = None,
    ):  # fmt: skip
        self.detector, self.classifier, self.margin = detector, classifier, margin
        self.rule, self.crop_filter = rule or DecisionRule(), crop_filter or CropFilter()

    def __call__(self, img: np.ndarray, boxes: np.ndarray | None = None) -> SceneResult:
        """boxes: given boxes (ground truth, `--oracle-boxes`) instead of the detector."""
        if boxes is None:
            boxes, conf = self.detector(img)
        else:
            boxes = np.asarray(boxes, float).reshape(-1, 4)
            conf = np.ones(len(boxes))
        if len(boxes) == 0:
            return SceneResult()
        ok = [self.crop_filter.exploitable(img, b) for b in boxes]
        kept = [crop(img, b, self.margin) for b, k in zip(boxes, ok, strict=True) if k]
        heads = iter(self.classifier(kept))
        leaves = []
        for b, c, k in zip(boxes, conf, ok, strict=True):
            box = tuple(map(float, b))
            if not k:
                leaves.append(Leaf(box, float(c), "", NON_CLASSE, math.nan, "", math.nan, False))
                continue
            r = next(heads)
            leaves.append(Leaf(box, float(c), r["espece"], r["sante"], r["p_anormal"],
                               r["classe"], r["classe_conf"]))  # fmt: skip
        return scene_result(leaves, self.rule)


@dataclass
class Scene:
    """Annotated image: pixel boxes, the sante and, if known, the classe of each box (None:
    ambiguous class, docs/02 §2)."""

    path: Path
    boxes: np.ndarray
    sante: list[str]
    classe: list[str | None] | None = None


def plantdoc_scenes(data_dir: Path, split: str = "test") -> list[Scene]:
    """PlantDoc scenes of a source split (train / test), or `val`: plantdoc_val_scenes."""
    if split == "val":
        return plantdoc_val_scenes(data_dir)
    taxo = load_taxonomy()
    scenes = []
    for xml_path in sorted((data_dir / "plantdoc" / split).glob("*.xml")):
        try:
            found = voc_boxes(xml_path)
        except (ET.ParseError, OSError, TypeError, ValueError):
            continue
        if found is None or not found[2]:
            continue
        img_path, _, boxes = found
        known = [(lbl, b) for lbl, b in boxes if taxo.has("plantdoc", lbl)]
        if known:
            infos = [taxo.lookup("plantdoc", lbl) for lbl, _ in known]
            scenes.append(Scene(
                img_path,
                np.array([b for _, b in known], float),
                [i.sante for i in infos],
                [None if i.ambigu else i.classe for i in infos],
            ))  # fmt: skip
    return scenes


def plantdoc_val_scenes(data_dir: Path, yolo_dir: Path | None = None) -> list[Scene]:
    """Tuning set (docs/15 B): PlantDoc TRAIN scenes put in `val` by build_yolo_dataset."""
    import pandas as pd

    from vision.labeling.build_yolo_dataset import MANIFEST, OUT_NAME

    manifest = pd.read_parquet((yolo_dir or data_dir / OUT_NAME) / MANIFEST)
    val = manifest[(manifest["source"] == "plantdoc") & (manifest["split"] == "val")]
    keep = set(val["path"])
    root = data_dir.resolve()
    return [
        s for s in plantdoc_scenes(data_dir, "train")
        if str(s.path.resolve().relative_to(root)) in keep
    ]  # fmt: skip


def match(gt: np.ndarray, pred: np.ndarray, iou: float = IOU_MATCH) -> list[tuple[int, int]]:
    """Greedy one-to-one (gt, pred) pairs by decreasing IoU, IoU >= iou."""
    if len(gt) == 0 or len(pred) == 0:
        return []
    m = box_iou(gt, pred)
    pairs, used_g, used_p = [], set(), set()
    for flat in np.argsort(-m, axis=None):
        g, p = np.unravel_index(flat, m.shape)
        if m[g, p] < iou:
            break
        if g not in used_g and p not in used_p:
            pairs.append((int(g), int(p)))
            used_g.add(g)
            used_p.add(p)
    return pairs


def ratio(a: float, b: float) -> float:
    return float(a / b) if b else float("nan")


def _pred_boxes(res: SceneResult) -> np.ndarray:
    return np.array([leaf.box for leaf in res.leaves], float).reshape(-1, 4)


def image_rates(abnormal_gt: np.ndarray, decided: np.ndarray) -> tuple[float, float]:
    """(image recall of abnormal plants, false alarm rate on healthy images)."""
    abnormal_gt, decided = np.asarray(abnormal_gt, bool), np.asarray(decided, bool)
    return (
        ratio((decided & abnormal_gt).sum(), abnormal_gt.sum()),
        ratio((decided & ~abnormal_gt).sum(), (~abnormal_gt).sum()),
    )


def abnormal_scenes(scenes: Sequence[Scene]) -> np.ndarray:
    return np.array(["anormal" in sc.sante for sc in scenes], bool)


def evaluate(
    pipeline: TwoStagePipeline, scenes: Sequence[Scene], oracle: bool = False
) -> tuple[dict, list]:
    """End-to-end metrics and per-scene results; oracle: ground truth boxes classified."""
    results = [
        pipeline(read_rgb(sc.path), sc.boxes if oracle else None) for sc in scenes
    ]  # fmt: skip
    return scene_metrics(scenes, results), results


def scene_metrics(scenes: Sequence[Scene], results: Sequence[SceneResult]) -> dict:
    """Detection, leaf and image metrics of stored results (no inference)."""
    n_gt = n_found = n_pred = n_out = 0
    sante_ok = n_cls = anormal_gt = anormal_hit = sain_gt = sain_hit = 0
    for sc, res in zip(scenes, results, strict=True):
        pairs = match(sc.boxes, _pred_boxes(res))
        n_gt, n_found, n_pred = n_gt + len(sc.boxes), n_found + len(pairs), n_pred + len(res.leaves)
        n_out += sum(not lf.exploitable for lf in res.leaves)
        for g, p in pairs:
            leaf = res.leaves[p]
            if not leaf.exploitable:
                continue
            n_cls += 1
            sante_ok += leaf.sante == sc.sante[g]
            if sc.sante[g] == "anormal":
                anormal_gt += 1
                anormal_hit += leaf.sante == "anormal"
            else:
                sain_gt += 1
                sain_hit += leaf.sante == "sain"
    gt = abnormal_scenes(scenes)
    recall, fp = image_rates(gt, [r.plante_anormale for r in results])
    return {
        "n_images": len(scenes),
        "detection/recall_feuille": ratio(n_found, n_gt),
        "detection/precision_feuille": ratio(n_found, n_pred),
        "feuilles/sante_accuracy": ratio(sante_ok, n_cls),
        "feuilles/recall_anormal": ratio(anormal_hit, anormal_gt),
        "feuilles/specificite": ratio(sain_hit, sain_gt),
        "crops/part_ecartes": ratio(n_out, n_pred),
        "image/recall_plante_anormale": recall,
        "image/faux_positifs_sain": fp,
        "n_images_anormales": int(gt.sum()),
        "n_images_saines": int((~gt).sum()),
        "n_feuilles_verite": n_gt,
        "n_detections": n_pred,
        "n_appariees": n_found,
    }


# ------------------------------------------------------------------------- decision (A4, B)


def rescore(results: Sequence[SceneResult], rule: DecisionRule) -> list[SceneResult]:
    """Same leaves, image decision of another rule."""
    return [scene_result(r.leaves, rule) for r in results]


def apply_crop_filter(
    scenes: Sequence[Scene], results: Sequence[SceneResult], crop_filter: CropFilter,
    rule: DecisionRule,
) -> list[SceneResult]:  # fmt: skip
    """Stored results as if the crop filter had run before classification (B3)."""
    out = []
    for sc, res in zip(scenes, results, strict=True):
        img = read_rgb(sc.path) if crop_filter.actif and res.leaves else None
        leaves = [
            lf if not lf.exploitable or crop_filter.exploitable(img, lf.box)
            else replace(lf, sante=NON_CLASSE, p_anormal=math.nan, exploitable=False)
            for lf in res.leaves
        ]  # fmt: skip
        out.append(scene_result(leaves, rule))
    return out


def sweep(
    scenes: Sequence[Scene], results: Sequence[SceneResult], rule: DecisionRule,
    seuils: Sequence[float] = SEUILS,
) -> list[dict]:  # fmt: skip
    """Image recall and false alarms per threshold of the rule (scores do not depend on it)."""
    gt = abnormal_scenes(scenes)
    scores = np.array([scene_score(r.leaves, rule) for r in results])
    rows = []
    for s in seuils:
        recall, fp = image_rates(gt, scores >= s)
        rows.append({"seuil": float(s), "recall": recall, "faux_positifs": fp})
    return rows


def bootstrap_ci(
    scenes: Sequence[Scene], results: Sequence[SceneResult], n: int = 1000, seed: int = 0,
    level: float = 0.95,
) -> dict[str, list[float]]:  # fmt: skip
    """Percentile bootstrap (images resampled) of the two image metrics."""
    gt = abnormal_scenes(scenes)
    dec = np.array([r.plante_anormale for r in results], bool)
    rng = np.random.default_rng(seed)
    stats = []
    for _ in range(n):
        i = rng.integers(0, len(gt), len(gt))
        stats.append(image_rates(gt[i], dec[i]))
    stats = np.array(stats, float)
    q = [100 * (1 - level) / 2, 100 * (1 + level) / 2]
    out = {}
    for j, k in enumerate(("image/recall_plante_anormale", "image/faux_positifs_sain")):
        col = stats[:, j][~np.isnan(stats[:, j])]
        out[k] = [float(v) for v in np.percentile(col, q)] if len(col) else [math.nan] * 2
    return out


def compare_sources(
    detector: Detector, classifier: Classifier, scenes: Sequence[Scene],
    rule: DecisionRule | None = None, crop_filter: CropFilter | None = None,
):  # fmt: skip
    """docs/15 A3: ground truth boxes (margin 0 and 0.1) vs detections (margin 0.1)."""
    import pandas as pd

    keys = ["feuilles/sante_accuracy", "feuilles/recall_anormal", "feuilles/specificite",
            "image/recall_plante_anormale", "image/faux_positifs_sain"]  # fmt: skip
    rows = {}
    for name, oracle, margin in [
        ("vérité, marge 0", True, 0.0),
        ("vérité, marge 0,1", True, 0.1),
        ("détecteur, marge 0,1", False, 0.1),
    ]:
        pipe = TwoStagePipeline(detector, classifier, margin, rule, crop_filter)
        metrics, _ = evaluate(pipe, scenes, oracle=oracle)
        rows[name] = {k: metrics[k] for k in keys}
    return pd.DataFrame(rows).T


# ------------------------------------------------------------------------- audit (A4)


def unmatched_detections(scenes, results) -> list[tuple[int, int]]:
    """(scene, leaf) of the detections matching no ground truth box."""
    out = []
    for i, (sc, res) in enumerate(zip(scenes, results, strict=True)):
        matched = {p for _, p in match(sc.boxes, _pred_boxes(res))}
        out += [(i, j) for j in range(len(res.leaves)) if j not in matched]
    return out


def audit_false_positives(
    scenes, results, out_dir: Path, n: int = 50, seed: int = 0
) -> tuple[Path, Path]:
    """Numbered sheet of n random unmatched detections + CSV to fill by hand.

    Column `vraie_feuille`: 1 if the crop is a real leaf PlantDoc did not annotate, 0
    otherwise; then corrected_precision().
    """
    import csv

    from matplotlib.figure import Figure

    pool = unmatched_detections(scenes, results)
    rng = np.random.default_rng(seed)
    picked = [pool[i] for i in rng.permutation(len(pool))[:n]]
    cols = 10
    rows = max(1, -(-len(picked) // cols))
    fig = Figure(figsize=(cols * 1.6, rows * 1.8))
    axes = np.atleast_1d(fig.subplots(rows, cols)).ravel()
    for ax in axes:
        ax.axis("off")
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "audit_fp.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "image", "x0", "y0", "x1", "y1", "conf", "vraie_feuille"])
        for k, (ax, (i, j)) in enumerate(zip(axes, picked, strict=False)):
            leaf = results[i].leaves[j]
            ax.imshow(crop(read_rgb(scenes[i].path), leaf.box, 0.1))
            ax.set_title(f"{k} ({leaf.conf:.2f})", fontsize=7)
            w.writerow([k, str(scenes[i].path), *(round(v, 1) for v in leaf.box),
                        round(leaf.conf, 3), ""])  # fmt: skip
    fig.suptitle("détections sans boîte de vérité : vraie feuille non annotée ?")
    fig.tight_layout()
    png = out_dir / "audit_fp.png"
    fig.savefig(png, dpi=110)
    return png, csv_path


def corrected_precision(csv_path: Path, metrics: dict) -> dict:
    """Leaf precision counting the audited share of real leaves among unmatched detections."""
    import pandas as pd

    audit = pd.read_csv(csv_path)
    filled = pd.to_numeric(audit["vraie_feuille"], errors="coerce").dropna()
    if filled.empty:
        raise ValueError(f"{csv_path} : colonne vraie_feuille vide")
    share = float(filled.mean())
    n_pred, n_found = metrics["n_detections"], metrics["n_appariees"]
    return {
        "audit/n": len(filled),
        "audit/part_vraies_feuilles": share,
        "detection/precision_feuille_corrigee": ratio(n_found + share * (n_pred - n_found), n_pred),
    }


# ------------------------------------------------------------------------- report


def save_report(
    out_dir: Path, split: str, scenes, results, metrics: dict, rule: DecisionRule,
    detector: str = "", classifier: str = "", n_boot: int = 1000, suffix: str = "",
) -> Path:  # fmt: skip
    """two_stage_<split><suffix>.json: metrics, rule, sweep, CI, per scene results."""
    payload = {
        "detector": str(detector),
        "classifier": str(classifier),
        "regle": rule.model_dump(),
        "metrics": metrics,
        "balayage": sweep(scenes, results, rule),
        "ic95": bootstrap_ci(scenes, results, n_boot) if n_boot else {},
        "scenes": [
            {"path": str(s.path), **asdict(r)} for s, r in zip(scenes, results, strict=True)
        ],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"two_stage_{split}{suffix}.json"
    out.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
    return out


def plot_sweep(rows: list[dict], path: Path | None = None, cible_fp: float = 0.15):
    """Image recall and false alarms vs threshold (A4)."""
    from matplotlib.figure import Figure

    s = [r["seuil"] for r in rows]
    fig = Figure(figsize=(6, 3.5))
    ax = fig.subplots()
    ax.plot(s, [r["recall"] for r in rows], "o-", label="rappel « plante anormale »")
    ax.plot(s, [r["faux_positifs"] for r in rows], "s-", label="faux positifs (images saines)")
    ax.axhline(cible_fp, color="grey", ls="--", lw=0.8, label=f"cible FP {cible_fp:g}")
    ax.axhline(0.90, color="grey", ls=":", lw=0.8, label="cible rappel 0,90")
    ax.set(xlabel="seuil", ylim=(0, 1.02))
    ax.legend(fontsize=7)
    fig.tight_layout()
    if path is not None:
        fig.savefig(path, dpi=120)
    return fig


def plot_examples(scenes, results, path: Path, n: int = 12, seed: int = 0) -> None:
    from matplotlib.figure import Figure

    from vision.labeling.build_yolo_dataset import draw_boxes

    idx = np.random.default_rng(seed).permutation(len(scenes))[:n]
    cols = 4
    rows = max(1, -(-len(idx) // cols))
    fig = Figure(figsize=(cols * 3.2, rows * 3.2))
    axes = np.atleast_1d(fig.subplots(rows, cols)).ravel()
    for ax in axes:
        ax.axis("off")
    for ax, i in zip(axes, idx, strict=False):
        img = draw_boxes(read_rgb(scenes[i].path), scenes[i].boxes, color=(255, 255, 255))
        for leaf in results[i].leaves:
            if not leaf.exploitable:
                img = draw_boxes(img, [leaf.box], (128, 128, 128), ["écartée"])
                continue
            color = (255, 0, 0) if leaf.sante == "anormal" else (0, 200, 0)
            img = draw_boxes(img, [leaf.box], color, [f"{leaf.p_anormal:.2f}"])
        ax.imshow(img)
        title = "anormale" if results[i].plante_anormale else "saine"
        ax.set_title(f"{scenes[i].path.name[:24]}\n→ {title}", fontsize=6)
    fig.suptitle("blanc : vérité ; rouge / vert : feuille prédite anormale / saine")
    fig.tight_layout()
    fig.savefig(path, dpi=130)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--detector", type=Path, help="best.pt YOLO (inutile avec --oracle-boxes)")
    parser.add_argument("--classifier", required=True, help="run MLflow ou chemin de best.pt")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--split", default="test", help="PlantDoc : test, val (réglage), train")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--margin", type=float, default=0.1)
    parser.add_argument("--oracle-boxes", action="store_true", help="classe les boîtes de vérité")
    parser.add_argument("--edge-config", type=Path, default=EDGE_CONFIG,
                        help="règle de décision et filtre des crops")  # fmt: skip
    parser.add_argument("--agregation", default=None, help="remplace decision.agregation")
    parser.add_argument("--seuil", type=float, default=None, help="remplace decision.seuil")
    parser.add_argument("--n-boot", type=int, default=1000)
    parser.add_argument("--device", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.detector is None and not args.oracle_boxes:
        parser.error("--detector requis sans --oracle-boxes")

    rule, crop_filter = load_decision(args.edge_config)
    update = {
        k: v for k, v in (("agregation", args.agregation), ("seuil", args.seuil)) if v is not None
    }
    rule = DecisionRule(**{**rule.model_dump(), **update})
    ckpt = Path(args.classifier)
    if not ckpt.exists():
        ckpt = RUNS_DIR / args.classifier / "best.pt"
    device = pick_device(args.device)
    detector = YoloDetector(args.detector, args.conf, device=str(device)) if args.detector else None
    pipeline = TwoStagePipeline(
        detector, CropClassifier(ckpt, device), args.margin, rule, crop_filter
    )
    scenes = plantdoc_scenes(args.data_dir, args.split)
    if args.limit:
        scenes = scenes[: args.limit]
    metrics, results = evaluate(pipeline, scenes, oracle=args.oracle_boxes)
    suffix = f"_oracle_m{args.margin:g}" if args.oracle_boxes else ""
    out_dir = REPORTS_DIR / ckpt.parent.name
    out = save_report(out_dir, args.split, scenes, results, metrics, rule,
                      args.detector or "oracle", ckpt, args.n_boot, suffix)  # fmt: skip
    plot_examples(scenes, results, out.with_suffix(".png"))
    for k, v in metrics.items():
        print(f"{k:36s} {v:.4f}" if isinstance(v, float) else f"{k:36s} {v}")
    log.info("-> %s", out)


if __name__ == "__main__":
    main()
