"""Classifier metrics shared by training (val) and evaluation (docs/03 §4)."""

import math
from collections.abc import Collection
from dataclasses import dataclass

import numpy as np
import torch
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from torch.utils.data import DataLoader

from vision.datasets.batch_augment import BatchAugment
from vision.datasets.dataset import HEADS, IGNORE_INDEX, LabelSpace

ANORMAL = 1  # index of "anormal" in LabelSpace.sante
# Specificity required of the sante head (docs/18 V2, docs/15 §2: false alarms < 15 %).
SPEC_MIN = 0.85
# Share of the correct classe predictions kept by the choice of classe_conf_min (docs/22 L12).
CONF_RECALL_MIN = 0.80


@dataclass
class Predictions:
    logits: dict[str, np.ndarray]  # head -> (n, k) float32
    targets: np.ndarray  # (n, 3) int64, HEADS order

    def probs(self, head: str) -> np.ndarray:
        return torch.from_numpy(self.logits[head]).float().softmax(1).numpy()

    def target(self, head: str) -> np.ndarray:
        return self.targets[:, HEADS.index(head)]

    def subset(self, mask: np.ndarray) -> "Predictions":
        return Predictions({h: v[mask] for h, v in self.logits.items()}, self.targets[mask])


@torch.no_grad()
def collect_predictions(
    model: torch.nn.Module, loader: DataLoader, device: torch.device, limit_batches: int = 0
) -> Predictions:
    """Logits of a loader of uint8 images, normalized on the device (fp16 on CUDA)."""
    model.eval()
    prepare = BatchAugment("eval")
    logits = {h: [] for h in HEADS}
    targets = []
    for b, (x, y) in enumerate(loader):
        if limit_batches and b >= limit_batches:
            break
        x = prepare(x.to(device, non_blocking=True)).contiguous(memory_format=torch.channels_last)
        with torch.autocast(device.type, dtype=torch.float16, enabled=device.type == "cuda"):
            out = model(x)
        for h, o in zip(HEADS, out, strict=True):
            logits[h].append(o.float().cpu().numpy())
        targets.append(y.numpy())
    return Predictions({h: np.concatenate(v) for h, v in logits.items()}, np.concatenate(targets))


def confidence_bins(conf: np.ndarray, correct: np.ndarray, n_bins: int = 15) -> list[dict]:
    """Non-empty confidence bins: mean confidence, accuracy and count."""
    conf, correct = np.asarray(conf, float), np.asarray(correct, bool)
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        b = (conf > lo) & (conf <= hi)
        if b.any():
            out.append(
                {"conf": float(conf[b].mean()), "exactitude": float(correct[b].mean()),
                 "n": int(b.sum())}
            )  # fmt: skip
    return out


def calibration_error(conf: np.ndarray, correct: np.ndarray, n_bins: int = 15) -> float:
    """ECE from the confidence of the predicted class and whether it is right."""
    bins = confidence_bins(conf, correct, n_bins)
    return float(sum(b["n"] * abs(b["exactitude"] - b["conf"]) for b in bins) / len(conf))


def reliability_curve(probs: np.ndarray, target: np.ndarray, n_bins: int = 15) -> list[dict]:
    return confidence_bins(probs.max(1), probs.argmax(1) == target, n_bins)


def expected_calibration_error(probs: np.ndarray, target: np.ndarray, n_bins: int = 15) -> float:
    return calibration_error(probs.max(1), probs.argmax(1) == target, n_bins)


def negative_log_likelihood(probs: np.ndarray, target: np.ndarray) -> float:
    p = probs[np.arange(len(target)), target]
    return float(-np.log(np.clip(p, 1e-12, 1.0)).mean())


def confidence_threshold(
    conf: np.ndarray, correct: np.ndarray, recall_min: float = CONF_RECALL_MIN
) -> dict[str, float]:
    """Highest confidence threshold still keeping recall_min of the correct predictions
    (`classe_conf_min` of edge/controller/regles.yaml, docs/22 L12), with the accuracy of the
    predictions kept and their share. nan without a correct prediction."""
    conf, correct = np.asarray(conf, float), np.asarray(correct, bool)
    good = np.sort(conf[correct])
    if not len(good):
        return dict.fromkeys(("seuil", "rappel", "exactitude", "couverture"), float("nan"))
    # At most n - ceil(recall_min * n) correct predictions may fall under the threshold.
    seuil = float(good[len(good) - max(1, math.ceil(recall_min * len(good) - 1e-9))])
    return {"seuil": seuil, **confidence_rates(conf, correct, seuil)}


def confidence_rates(conf: np.ndarray, correct: np.ndarray, seuil: float) -> dict[str, float]:
    """Share of the correct predictions kept at conf >= seuil, accuracy and share of the kept."""
    conf, correct = np.asarray(conf, float), np.asarray(correct, bool)
    kept = conf >= seuil
    return {
        "rappel": float(kept[correct].mean()) if correct.any() else float("nan"),
        "exactitude": float(correct[kept].mean()) if kept.any() else float("nan"),
        "couverture": float(kept.mean()) if len(kept) else float("nan"),
    }


def top_k_accuracy(probs: np.ndarray, target: np.ndarray, k: int) -> float:
    top = np.argsort(-probs, axis=1)[:, :k]
    return float((top == target[:, None]).any(1).mean())


def threshold_at_specificity(
    p_anormal: np.ndarray, y: np.ndarray, spec_min: float = SPEC_MIN
) -> float:
    """Lowest threshold s on p_anormal (anormal when p >= s) whose specificity on the healthy
    rows of y is >= spec_min: the highest recall under that constraint. nan without a
    healthy row."""
    sain = np.sort(np.asarray(p_anormal, float)[np.asarray(y) != ANORMAL])
    if not len(sain):
        return float("nan")
    k = math.ceil(spec_min * len(sain) - 1e-9)  # healthy rows that must stay under s
    return 0.0 if k == 0 else float(np.nextafter(sain[k - 1], np.inf))


def rates_at(p_anormal: np.ndarray, y: np.ndarray, seuil: float) -> dict[str, float]:
    """Recall of anormal and specificity when anormal means p_anormal >= seuil."""
    y = np.asarray(y)
    pred = np.asarray(p_anormal) >= seuil
    ab, sain = y == ANORMAL, y != ANORMAL
    return {
        "recall": float(pred[ab].mean()) if ab.any() else float("nan"),
        "specificite": float((~pred[sain]).mean()) if sain.any() else float("nan"),
    }


def sante_metrics(p: Predictions) -> dict[str, float]:
    y = p.target("sante")
    probs = p.probs("sante")
    pred = probs.argmax(1)
    both = len(np.unique(y)) == 2
    out = {
        "sante/recall_anormal": recall_score(y, pred, pos_label=ANORMAL, zero_division=0),
        "sante/specificite": rates_at(probs[:, ANORMAL], y, 0.5)["specificite"],
        "sante/precision_anormal": precision_score(y, pred, pos_label=ANORMAL, zero_division=0),
        "sante/f1_anormal": f1_score(y, pred, pos_label=ANORMAL, zero_division=0),
        "sante/f1_macro": f1_score(y, pred, average="macro", labels=[0, 1], zero_division=0),
        "sante/ece": expected_calibration_error(probs, y),
    }
    out["sante/auroc"] = roc_auc_score(y, probs[:, ANORMAL]) if both else float("nan")
    # Best recall at the required specificity, threshold set on these rows: the checkpoint
    # selection metric on val_xdomain (docs/18 V2). Not a test measure (optimistic).
    out["sante/rappel_spec85"] = (
        rates_at(probs[:, ANORMAL], y, threshold_at_specificity(probs[:, ANORMAL], y))["recall"]
        if both
        else float("nan")
    )
    return {k: float(v) for k, v in out.items()}


def espece_metrics(p: Predictions) -> dict[str, float]:
    y = p.target("espece")
    probs = p.probs("espece")
    pred = probs.argmax(1)
    return {
        "espece/accuracy": float(accuracy_score(y, pred)),
        "espece/f1_macro": float(f1_score(y, pred, average="macro", labels=np.unique(y))),
        "espece/ece": expected_calibration_error(probs, y),
    }


def classe_metrics(
    p: Predictions, labels: LabelSpace, restrict_to: Collection[str] | None = None
) -> dict[str, float]:
    """Macro F1 / top-k over non-ambiguous rows, optionally only the given classes.

    The macro average only covers classes present in the targets, so that a test set
    with fewer classes (PlantDoc) is not penalised for the classes it does not contain.
    """
    y = p.target("classe")
    keep = y != IGNORE_INDEX
    if restrict_to is not None:
        allowed = [labels.classes.index(c) for c in restrict_to if c in labels.classes]
        keep &= np.isin(y, allowed)
    if not keep.any():
        return {}
    y = y[keep]
    probs = p.probs("classe")[keep]
    pred = probs.argmax(1)
    return {
        "classe/f1_macro": float(f1_score(y, pred, average="macro", labels=np.unique(y))),
        "classe/accuracy": float(accuracy_score(y, pred)),
        "classe/top3": top_k_accuracy(probs, y, 3),
        "classe/ece": expected_calibration_error(probs, y),
        "classe/n": float(keep.sum()),
    }


def compute_metrics(
    p: Predictions, labels: LabelSpace, classe_restrict: Collection[str] | None = None
) -> dict[str, float]:
    return {
        **sante_metrics(p),
        **espece_metrics(p),
        **classe_metrics(p, labels, classe_restrict),
        "n": float(len(p.targets)),
    }


def confusion(p: Predictions, head: str, n_classes: int) -> np.ndarray:
    y = p.target(head)
    keep = y != IGNORE_INDEX
    pred = p.logits[head].argmax(1)
    if not keep.any():  # e.g. a source made only of ambiguous classes
        return np.zeros((n_classes, n_classes), dtype=np.int64)
    return confusion_matrix(y[keep], pred[keep], labels=list(range(n_classes)))
