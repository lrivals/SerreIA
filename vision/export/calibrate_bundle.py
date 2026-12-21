"""Temperatures of a bundle refitted on the outputs of the deployed model (docs/22 L12).

    # Quantized model, on the PC (Hailo Docker), before evaluate_backend and deploy.sh
    python -m vision.export.calibrate_bundle edge/models/v1 --backend har:edge/models/v1/clf.q.har
    # or on the ONNX of the bundle
    python -m vision.export.calibrate_bundle edge/models/v1

INT8 changes the logits, so the temperatures fitted on the PyTorch model (vision.eval.temperature)
do not carry over to the HEF. Same method here, on the val_xdomain split of the index (never
test_xdomain), through the backend itself. Written to the manifest: `temperature_hef` for hailo:
and har:, `temperature` for onnx:.
"""

import argparse
import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from edge.vision.bundle import load_manifest
from edge.vision.classifier import EdgeClassifier
from vision.datasets.build_index import DATA_DIR, INDEX_NAME
from vision.datasets.dataset import HEADS, LabelSpace, load_index, read_rgb, stratified_subset
from vision.eval.temperature import fit_heads
from vision.export.evaluate_backend import make_backend
from vision.export.package import write_manifest

log = logging.getLogger(__name__)

SPLIT = "val_xdomain"


def fit_backend(clf: EdgeClassifier, df: pd.DataFrame, data_dir: Path, labels: LabelSpace) -> dict:
    """fit_heads on the raw logits of a backend over the rows of the index."""
    targets = labels.encode(df)
    chunks = []
    for i in range(0, len(df), clf.batch):
        chunks.append(clf.logits([read_rgb(data_dir / p) for p in df["path"][i : i + clf.batch]]))
    logits = {h: np.concatenate([c[h] for c in chunks]) for h in HEADS}
    return fit_heads(logits, {h: targets[:, j] for j, h in enumerate(HEADS)})


def calibrate_bundle(
    bundle: Path, backend: str | None = None, data_dir: Path = DATA_DIR, n: int = 0
) -> dict:
    """Fits the temperatures, writes them to the manifest of the bundle, returns the report."""
    man = load_manifest(bundle)
    entry = man["classifieur"]
    spec = backend or f"onnx:{bundle}"
    index = load_index(data_dir / INDEX_NAME)
    df = index[index["split"] == SPLIT].reset_index(drop=True)
    if df.empty:
        raise ValueError(
            f"pas de split {SPLIT} dans l'index : relancer vision.datasets.build_index"
        )
    if n:
        df = stratified_subset(df, n, seed=0).reset_index(drop=True)
    clf = EdgeClassifier(make_backend(spec)[0], entry["labels"])
    report = fit_backend(clf, df, data_dir, LabelSpace.from_dict(entry["labels"]))
    if not report:
        raise ValueError(f"trop peu d'images étiquetées dans {SPLIT} : manifest inchangé")
    key = "temperature" if spec.startswith("onnx:") else "temperature_hef"
    entry[key] = {h: r["temperature"] for h, r in report.items()}
    write_manifest(bundle, man)
    log.info("%s : %s = %s", bundle, key, entry[key])
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--backend", default=None, help="onnx:, hailo: ou har: (défaut : ONNX)")
    parser.add_argument("--n", type=int, default=0, help="sous-échantillon stratifié")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    print(json.dumps(calibrate_bundle(args.bundle, args.backend, args.data_dir, args.n), indent=1))


if __name__ == "__main__":
    main()
