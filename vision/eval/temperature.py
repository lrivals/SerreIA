"""Post-hoc temperature scaling of the sante head (docs/15 B4, docs/14 §7 point 4).

python -m vision.eval.temperature --classifier <clf_run> [--margin 0.1] [--device cpu]

Fitted on the ground truth leaf crops of PlantDoc val (the tuning set of the decision rule,
docs/15 §4), so that p_anormal means the same thing from one model to the next before the
thresholds of common.decision are frozen. No training: one scalar T minimizing the NLL of
logits / T. Saved as runs/<clf_run>/temperature.json, read by two_stage.CropClassifier and
copied into the edge bundle manifest by vision.export.package.
"""

import argparse
import json
import logging
from collections.abc import Sequence
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

TEMPERATURE_FILE = "temperature.json"


def fit_temperature(logits: np.ndarray, targets: np.ndarray, max_iter: int = 200) -> float:
    """T > 0 minimizing the cross entropy of softmax(logits / T) (LBFGS on log T)."""
    import torch

    z = torch.as_tensor(np.asarray(logits), dtype=torch.float64)
    y = torch.as_tensor(np.asarray(targets), dtype=torch.long)
    log_t = torch.zeros(1, dtype=torch.float64, requires_grad=True)
    opt = torch.optim.LBFGS([log_t], lr=0.1, max_iter=max_iter, line_search_fn="strong_wolfe")

    def closure():
        opt.zero_grad()
        loss = torch.nn.functional.cross_entropy(z / log_t.exp(), y)
        loss.backward()
        return loss

    opt.step(closure)
    return float(log_t.detach().exp())


def softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(1, keepdims=True)


def read_temperature(ckpt: Path) -> float:
    """sante temperature saved next to a best.pt, 1 without it."""
    path = Path(ckpt).parent / TEMPERATURE_FILE
    if not path.exists():
        return 1.0
    return float(json.loads(path.read_text())["sante"])


def write_temperature(ckpt: Path, report: dict) -> Path:
    path = Path(ckpt).parent / TEMPERATURE_FILE
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False))
    return path


def calibrate_sante(classifier, scenes: Sequence, margin: float = 0.1) -> dict:
    """T of the sante head on the ground truth crops of the scenes, ECE before / after.

    classifier: two_stage.CropClassifier; scenes: two_stage.Scene.
    """
    from vision.datasets.dataset import read_rgb
    from vision.eval.metrics import expected_calibration_error
    from vision.labeling.yolo_format import crop

    crops, y = [], []
    for sc in scenes:
        img = read_rgb(sc.path)
        for box, sante in zip(sc.boxes, sc.sante, strict=True):
            crops.append(crop(img, box, margin))
            y.append(classifier.labels.sante.index(sante))
    if not crops:
        raise ValueError("aucune boîte de vérité")
    z = classifier.logits(crops)["sante"]
    y = np.array(y)
    t = fit_temperature(z, y)
    return {
        "sante": t,
        "n_crops": len(y),
        "ece_avant": expected_calibration_error(softmax(z), y),
        "ece_apres": expected_calibration_error(softmax(z / t), y),
        "marge": margin,
    }


def main() -> None:
    from vision.datasets.build_index import DATA_DIR
    from vision.eval.two_stage import CropClassifier, plantdoc_val_scenes
    from vision.train.train_classifier import RUNS_DIR, pick_device

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--classifier", required=True, help="run MLflow ou chemin de best.pt")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--margin", type=float, default=0.1)
    parser.add_argument("--device", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    ckpt = Path(args.classifier)
    if not ckpt.exists():
        ckpt = RUNS_DIR / args.classifier / "best.pt"
    clf = CropClassifier(ckpt, pick_device(args.device), temperature=1.0)
    report = calibrate_sante(clf, plantdoc_val_scenes(args.data_dir), args.margin)
    print(json.dumps(report, indent=1))
    log.info("-> %s", write_temperature(ckpt, report))


if __name__ == "__main__":
    main()
