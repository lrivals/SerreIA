"""Train the generic leaf / plant / fruit detector (docs/04-detection-yolo.md §3), in MLflow.

python -m vision.train.train_yolo --config configs/yolo_v8n.yaml [--set yolo.epochs=50]
python -m vision.train.train_yolo --config configs/yolo_v8n.yaml --eval-only <run_id>
Smoke test: --set yolo.epochs=1 yolo.fraction=0.05 yolo.batch=4 --device cpu

Ultralytics trains (COCO weights, mosaic, HSV) with an extra LED tint on part of each batch.
Its own MLflow integration is switched off: parameters, per-epoch metrics, mAP and per-class
recall go to the same store as the classifier. Weights: runs/<run_id>/best.pt.

best.pt is evaluated on val and test, and on their PlantDoc images only (data_plantdoc.yaml
of build_yolo_dataset, docs/15 A2): `test_plantdoc/mAP50` is the comparison metric between
runs. `--eval-only` re-evaluates an existing run and logs into it, without training.
"""

import argparse
import logging
import shutil
from pathlib import Path

import mlflow
import torch
from ultralytics import YOLO
from ultralytics.models.yolo.detect import DetectionTrainer

from vision.datasets.batch_augment import led_tint
from vision.train.config import apply_overrides, flatten, load_config, resolve
from vision.train.train_classifier import (
    RUNS_DIR,
    file_sha256,
    git_commit,
    seed_everything,
    setup_mlflow,
)

log = logging.getLogger(__name__)

ARTIFACT_EXTS = {".png", ".jpg", ".csv", ".yaml"}


def tint_batch(img: torch.Tensor, p: float) -> torch.Tensor:
    """LED tint on a random part (probability p per image) of a [0, 1] float batch."""
    if p <= 0:
        return img
    gate = (torch.rand(len(img), 1, 1, 1, device=img.device) < p).to(img.dtype)
    return torch.lerp(img, led_tint(img), gate)


class SerreTrainer(DetectionTrainer):
    """DetectionTrainer + LED tint, without Ultralytics' MLflow callbacks."""

    led_p = 0.0  # set by make_trainer

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for event, fns in self.callbacks.items():
            self.callbacks[event] = [f for f in fns if "mlflow" not in f.__module__]

    def preprocess_batch(self, batch: dict) -> dict:
        batch = super().preprocess_batch(batch)
        batch["img"] = tint_batch(batch["img"], self.led_p)
        return batch


def make_trainer(led_p: float) -> type[SerreTrainer]:
    return type("SerreTrainer", (SerreTrainer,), {"led_p": led_p})


def log_epoch(trainer) -> None:
    """on_fit_epoch_end: train losses, val metrics and losses, learning rate."""
    metrics = {}
    if trainer.tloss is not None:
        metrics |= trainer.label_loss_items(trainer.tloss, prefix="train")
    metrics |= {k: float(v) for k, v in (trainer.metrics or {}).items()}
    metrics |= {f"lr/{k}": float(v) for k, v in (trainer.lr or {}).items()}
    clean = {k.replace("(", "").replace(")", ""): v for k, v in metrics.items()}
    mlflow.log_metrics(clean, step=trainer.epoch)


def final_metrics(det_metrics, prefix: str = "test") -> dict[str, float]:
    """mAP@0.5, mAP@0.5:0.95, precision, recall, and recall / AP50 per class."""
    box = det_metrics.box
    out = {f"{prefix}/mAP50": float(box.map50), f"{prefix}/mAP50-95": float(box.map),
           f"{prefix}/precision": float(box.mp), f"{prefix}/recall": float(box.mr)}  # fmt: skip
    for i, c in enumerate(det_metrics.ap_class_index):
        name = det_metrics.names[int(c)]
        out[f"{prefix}/recall/{name}"] = float(box.r[i])
        out[f"{prefix}/ap50/{name}"] = float(box.ap50[i])
    return out


def eval_sets(data: Path) -> list[tuple[str, Path, str]]:
    """(prefix, data yaml, split): val and test, then PlantDoc only if the lists exist."""
    from vision.labeling.build_yolo_dataset import PLANTDOC_YAML

    sets = [("val", data, "val"), ("test", data, "test")]
    plantdoc = data.parent / PLANTDOC_YAML
    if plantdoc.exists():
        sets += [("val_plantdoc", plantdoc, "val"), ("test_plantdoc", plantdoc, "test")]
    else:
        log.warning("%s absent : build_yolo_dataset --plantdoc-lists", plantdoc)
    return sets


def evaluate_detector(
    weights: Path, data: Path, imgsz: int = 640, device=None, project: Path | None = None,
    name: str = "eval",
) -> dict[str, float]:  # fmt: skip
    """Metrics of every eval set, Ultralytics plots in <project>/<name>_<prefix>/."""
    model = YOLO(str(weights))
    out = {}
    for prefix, yaml_path, split in eval_sets(data):
        det = model.val(
            data=str(yaml_path), split=split, imgsz=imgsz, device=device,
            project=str(project or RUNS_DIR / "ultralytics"), name=f"{name}_{prefix}",
            exist_ok=True, plots=True,
        )  # fmt: skip
        out |= final_metrics(det, prefix)
    return out


def log_to_run(run_id: str, metrics: dict[str, float], cfg: dict) -> None:
    """Logs metrics into an existing MLflow run (re-evaluation without training)."""
    from mlflow.exceptions import MlflowException

    setup_mlflow(cfg)
    try:
        with mlflow.start_run(run_id=run_id):
            mlflow.log_metrics(metrics)
    except MlflowException as e:  # run of another store (Colab / PC)
        log.warning("run %s absent de %s : métriques non journalisées (%s)",
                    run_id, cfg["mlflow"]["tracking_uri"], e)  # fmt: skip


def eval_only(cfg: dict, run_id: str, device=None, runs_dir: Path = RUNS_DIR) -> dict:
    data = resolve(cfg["data"])
    metrics = evaluate_detector(
        runs_dir / run_id / "best.pt", data, cfg["yolo"]["imgsz"], device,
        runs_dir / "ultralytics", run_id,
    )  # fmt: skip
    log_to_run(run_id, metrics, cfg)
    return metrics


def run(cfg: dict, device: str | None = None, runs_dir: Path = RUNS_DIR) -> Path:
    seed_everything(cfg["seed"])
    data = resolve(cfg["data"])
    if not data.exists():
        raise FileNotFoundError(f"{data} absent : python -m vision.labeling.build_yolo_dataset")
    setup_mlflow(cfg)
    with mlflow.start_run() as active:
        run_id = active.info.run_id
        run_dir = runs_dir / run_id
        mlflow.log_params(flatten(cfg))
        mlflow.log_params(
            {"data_sha256": file_sha256(data), "git_commit": git_commit(), "device": str(device)}
        )
        mlflow.log_dict(cfg, "config.yaml")

        model = YOLO(cfg["model"])
        model.add_callback("on_fit_epoch_end", log_epoch)
        model.train(
            trainer=make_trainer(cfg["led_tint"]["p"]),
            data=str(data),
            device=device,
            seed=cfg["seed"],
            project=str(runs_dir / "ultralytics"),
            name=run_id,
            exist_ok=True,
            **cfg["yolo"],
        )
        save_dir = Path(model.trainer.save_dir)
        best = save_dir / "weights" / "best.pt"
        run_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(best, run_dir / "best.pt")

        # Final evaluation of best.pt: val and held-out test, all sources then PlantDoc only.
        metrics = evaluate_detector(
            run_dir / "best.pt", data, cfg["yolo"]["imgsz"], device, runs_dir / "ultralytics",
            run_id,
        )  # fmt: skip
        mlflow.log_metrics(metrics)
        for p in save_dir.iterdir():
            if p.suffix in ARTIFACT_EXTS:
                mlflow.log_artifact(str(p), "ultralytics")
        mlflow.log_artifact(str(run_dir / "best.pt"), "checkpoints")
    log.info(
        "run %s : test mAP50 %.3f (PlantDoc seul %.3f), mAP50-95 %.3f -> %s",
        run_id, metrics["test/mAP50"], metrics.get("test_plantdoc/mAP50", float("nan")),
        metrics["test/mAP50-95"], run_dir,
    )  # fmt: skip
    return run_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--set", nargs="*", default=[], metavar="CLE=VALEUR")
    parser.add_argument("--device", default=None, help="0, cpu… (défaut : Ultralytics choisit)")
    parser.add_argument("--eval-only", metavar="RUN_ID", help="réévalue un run, sans entraîner")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = apply_overrides(load_config(args.config), args.set)
    if args.eval_only:
        for k, v in eval_only(cfg, args.eval_only, args.device).items():
            print(f"{k:32s} {v:.4f}")
        return
    run(cfg, args.device)


if __name__ == "__main__":
    main()
