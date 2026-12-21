"""Post-hoc temperature scaling of the sante and classe heads (docs/15 B4, docs/22 L12).

python -m vision.eval.temperature --classifier <clf_run> [--margin 0.1] [--device cpu]

Fitted on the ground truth leaf crops of PlantDoc val (the tuning set of the decision rule,
docs/15 §4), so that p_anormal means the same thing from one model to the next before the
thresholds of common.decision are frozen; same for classe_conf and classe_conf_min. No training:
one scalar T per head minimizing the NLL of logits / T. The espece head is left as is: its
species is checked against the declared one, never thresholded. Saved as
runs/<clf_run>/temperature.json, read by two_stage.CropClassifier and copied into the edge
bundle manifest by vision.export.package.
"""

import argparse
import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np

from edge.vision.classifier import head_temperatures

log = logging.getLogger(__name__)

TEMPERATURE_FILE = "temperature.json"
CALIBRATED = ("sante", "classe")
# Under this many labelled crops, one temperature is noise: the head keeps T = 1.
N_MIN = 30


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


def fit_heads(logits: Mapping[str, np.ndarray], targets: Mapping[str, np.ndarray]) -> dict:
    """T, n, ECE and NLL before / after of each calibrated head.

    targets: index of the true label per head, negative (IGNORE_INDEX) for the rows to skip.
    A head with fewer than N_MIN labelled rows is left out (T = 1 when read back).
    """
    from vision.eval.metrics import expected_calibration_error as ece
    from vision.eval.metrics import negative_log_likelihood as nll

    out = {}
    for h in CALIBRATED:
        if h not in targets:
            continue
        y = np.asarray(targets[h])
        z, y = np.asarray(logits[h], np.float64)[y >= 0], y[y >= 0]
        if len(y) < N_MIN:
            log.warning("tête %s : %d exemples étiquetés, température non ajustée", h, len(y))
            continue
        t = fit_temperature(z, y)
        before, after = softmax(z), softmax(z / t)
        out[h] = {
            "temperature": t, "n": len(y),
            "ece_avant": ece(before, y), "ece_apres": ece(after, y),
            "nll_avant": nll(before, y), "nll_apres": nll(after, y),
        }  # fmt: skip
    return out


def read_temperatures(ckpt: Path) -> dict[str, float]:
    """Temperature per head saved next to a best.pt, 1 without it."""
    path = Path(ckpt).parent / TEMPERATURE_FILE
    saved = json.loads(path.read_text()) if path.exists() else {}
    return head_temperatures({h: saved[h] for h in CALIBRATED if h in saved})


def read_temperature(ckpt: Path) -> float:
    """sante temperature saved next to a best.pt, 1 without it."""
    return read_temperatures(ckpt)["sante"]


def write_temperature(ckpt: Path, report: dict) -> Path:
    path = Path(ckpt).parent / TEMPERATURE_FILE
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False))
    return path


def calibrate(classifier, scenes: Sequence, margin: float = 0.1) -> dict:
    """T of the sante and classe heads on the ground truth crops of the scenes.

    classifier: two_stage.CropClassifier; scenes: two_stage.Scene (their classe is optional).
    Keys `sante` and `classe`: the temperatures; `tetes`: the report of fit_heads.
    """
    from vision.datasets.dataset import IGNORE_INDEX, read_rgb
    from vision.labeling.yolo_format import crop

    known = {c: i for i, c in enumerate(classifier.labels.classes)}
    crops, sante, classe = [], [], []
    for sc in scenes:
        img = read_rgb(sc.path)
        classes = sc.classe or [None] * len(sc.boxes)
        for box, s, c in zip(sc.boxes, sc.sante, classes, strict=True):
            crops.append(crop(img, box, margin))
            sante.append(classifier.labels.sante.index(s))
            classe.append(known.get(c, IGNORE_INDEX))  # unknown to the model or ambiguous
    if not crops:
        raise ValueError("aucune boîte de vérité")
    heads = fit_heads(
        classifier.logits(crops), {"sante": np.array(sante), "classe": np.array(classe)}
    )
    return {
        **{h: r["temperature"] for h, r in heads.items()},
        "n_crops": len(crops),
        "tetes": heads,
        "marge": margin,
    }


def calibrate_sante(classifier, scenes: Sequence, margin: float = 0.1) -> dict:
    """calibrate(), flat report of the sante head on top (notebook 05)."""
    report = calibrate(classifier, scenes, margin)
    head = report["tetes"].get("sante")
    if head is None:
        raise ValueError(f"moins de {N_MIN} crops : température sante non ajustée")
    return {**report, "ece_avant": head["ece_avant"], "ece_apres": head["ece_apres"]}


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
    report = calibrate(clf, plantdoc_val_scenes(args.data_dir), args.margin)
    print(json.dumps(report, indent=1))
    log.info("-> %s", write_temperature(ckpt, report))


if __name__ == "__main__":
    main()
