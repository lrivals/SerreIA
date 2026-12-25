"""Train the multi-head classifier (docs/03-classifieur.md §2), tracked in MLflow.

python -m vision.train.train_classifier --config configs/clf_effnet_b0.yaml [--set train.epochs=5]
Several seeds (docs/18 V3), one run each: --seeds 42 43 44 (or a `seeds:` list in the config)
Smoke test: --subset 512 --limit-batches 5 --device cpu

Each epoch is evaluated on val (in domain) and on val_xdomain (PlantDoc TRAIN crops, out of
domain); the best checkpoint is chosen on `train.select_split` / `train.select_metric`
(docs/18 V2: recall of anormal at 0.85 specificity on val_xdomain).
"""

import argparse
import hashlib
import logging
import math
import random
import subprocess
from pathlib import Path

import mlflow
import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.utils.data import DataLoader

from vision.datasets.augment import BackgroundPaster, build_transform
from vision.datasets.batch_augment import BatchAugment
from vision.datasets.dataset import (
    IGNORE_INDEX,
    LabelSpace,
    PlantDataset,
    load_index,
    make_sampler,
    stratified_subset,
)
from vision.datasets.taxonomy import load_taxonomy
from vision.eval.metrics import collect_predictions, compute_metrics
from vision.models.multihead import build_model
from vision.train.config import ROOT, apply_overrides, flatten, load_config, resolve

log = logging.getLogger(__name__)

RUNS_DIR = ROOT / "runs"
XDOMAIN = "val_xdomain"  # out of domain tuning split (docs/18 V2)


def selection(cfg: dict, has_xdomain: bool) -> tuple[str, str]:
    """(split, metric) choosing the best checkpoint: `train.select_split` (default val), back
    to val with a warning when the index has no val_xdomain (built before docs/18 V2)."""
    t = cfg["train"]
    split = t.get("select_split", "val")
    if split not in ("val", XDOMAIN):
        raise ValueError(f"train.select_split inconnu : {split!r} (val ou {XDOMAIN})")
    if split == XDOMAIN and not has_xdomain:
        log.warning("index sans %s (à reconstruire, docs/18 V2) : sélection sur val", XDOMAIN)
        split = "val"
    return split, t["select_metric"]


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def seed_configs(cfg: dict, seeds: list[int] | None = None) -> list[dict]:
    """One config per seed (docs/18 V3): `seeds` argument, else the config's `seeds:` list,
    else its single `seed`. Each copy has `seed` set and no `seeds` list."""
    seeds = seeds or cfg.get("seeds") or [cfg["seed"]]
    base = {k: v for k, v in cfg.items() if k != "seeds"}
    return [{**base, "seed": int(s)} for s in dict.fromkeys(seeds)]


def _worker_init(worker_id: int) -> None:
    seed = torch.initial_seed() % 2**32
    random.seed(seed)
    np.random.seed(seed)


def pick_device(name: str | None) -> torch.device:
    if name:
        return torch.device(name)
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def make_loader(
    df: pd.DataFrame,
    labels: LabelSpace,
    cfg: dict,
    *,
    train: bool,
    bg_paster: BackgroundPaster | None = None,
) -> DataLoader:
    d = cfg["data"]
    level = cfg["augment"]["level"] if train else "eval"
    ds = PlantDataset(
        df, labels, build_transform(level, d["size"]), resolve(d["data_dir"]), bg_paster
    )
    return DataLoader(
        ds,
        batch_size=cfg["train"]["batch_size"],
        sampler=make_sampler(df, cfg["seed"]) if train else None,
        num_workers=d["num_workers"],
        pin_memory=torch.cuda.is_available(),
        drop_last=train and len(ds) > cfg["train"]["batch_size"],
        persistent_workers=d["num_workers"] > 0,
        prefetch_factor=4 if d["num_workers"] > 0 else None,
        worker_init_fn=_worker_init,
    )


def make_bg_paster(cfg: dict, df: pd.DataFrame) -> BackgroundPaster | None:
    """None when the config disables it, or when `dir` has no image (warning, docs/18 V1)."""
    bg = cfg["augment"]["background"]
    if not bg["enabled"]:
        return None
    data_dir = resolve(cfg["data"]["data_dir"])
    masked = [data_dir / p for p in df["mask_path"].dropna()]
    paster = BackgroundPaster(
        resolve(bg["dir"]),
        extra_leaf_pool=masked,
        p=bg["p"],
        p_multi=bg["p_multi"],
        extra_leaves=tuple(bg["extra_leaves"]),
        feather=bg["feather"],
        harmonize=bg["harmonize"],
    )
    return paster if paster.enabled else None


def background_params(cfg: dict, paster: BackgroundPaster | None) -> dict:
    """What a run says about its backgrounds (docs/24 P3): effective or not, how many, which set.

    `background_manifest_sha256` is the SHA-256 of `manifest.csv` in `dir` (written by
    tools/collect_backgrounds.py), empty without manifest: the 12 runs of P3 must share it.
    """
    manifest = resolve(cfg["augment"]["background"]["dir"]) / "manifest.csv"
    return {
        # False when background.enabled is true but `dir` is empty (docs/18 V1):
        # such a run is not a background ablation (docs/14 §4.2).
        "background_effective": paster is not None,
        "background_n": len(paster.backgrounds) if paster is not None else 0,
        "background_manifest_sha256": (
            file_sha256(manifest) if paster is not None and manifest.is_file() else ""
        ),
    }


class MultiHeadLoss(nn.Module):
    def __init__(self, cfg: dict):
        super().__init__()
        ls = cfg["label_smoothing"]
        self.ce = nn.CrossEntropyLoss(label_smoothing=ls)
        self.ce_classe = nn.CrossEntropyLoss(label_smoothing=ls, ignore_index=IGNORE_INDEX)
        self.w = (cfg["w_espece"], cfg["w_sante"], cfg["w_classe"])

    def forward(self, out: tuple[torch.Tensor, ...], y: torch.Tensor) -> dict[str, torch.Tensor]:
        espece, sante, classe = out
        parts = {"espece": self.ce(espece, y[:, 0]), "sante": self.ce(sante, y[:, 1])}
        # A batch made only of ambiguous classes would give NaN.
        has_classe = (y[:, 2] != IGNORE_INDEX).any()
        parts["classe"] = self.ce_classe(classe, y[:, 2]) if has_classe else classe.sum() * 0.0
        weighted = zip(self.w, ("espece", "sante", "classe"), strict=True)
        parts["total"] = sum(w * parts[k] for w, k in weighted)
        return parts


def warmup_cosine(warmup_steps: int, total_steps: int):
    def f(step: int) -> float:
        if step < warmup_steps:
            return (step + 1) / warmup_steps
        progress = (step - warmup_steps) / max(1, total_steps - warmup_steps)
        return 0.5 * (1.0 + math.cos(math.pi * min(1.0, progress)))

    return f


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_commit() -> str:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True)
        return sha + ("-dirty" if dirty.strip() else "")
    except (OSError, subprocess.CalledProcessError):
        return "inconnu"


def save_checkpoint(path: Path, model: nn.Module, cfg: dict, labels: LabelSpace, **extra) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {"model": model.state_dict(), "config": cfg, "labels": labels.to_dict(), **extra}, path
    )


def load_checkpoint(path: Path, device: torch.device | str = "cpu"):
    """(model in eval mode, LabelSpace, config) from a best.pt."""
    ckpt = torch.load(path, map_location=device, weights_only=False)
    labels = LabelSpace.from_dict(ckpt["labels"])
    model = build_model(ckpt["config"], labels.sizes(), pretrained=False)
    model.load_state_dict(ckpt["model"])
    return model.to(device).eval(), labels, ckpt["config"]


def setup_mlflow(cfg: dict) -> None:
    """A plain path is a local SQLite store, artifacts in an `artifacts/` folder next to it.

    (MLflow 3 refuses the old file store `mlruns/` by default.)
    """
    uri, name = cfg["mlflow"]["tracking_uri"], cfg["mlflow"]["experiment"]
    artifacts = None
    if "://" not in uri:
        db = resolve(uri)
        db.parent.mkdir(parents=True, exist_ok=True)
        uri, artifacts = f"sqlite:///{db}", (db.parent / "artifacts").as_uri()
    mlflow.set_tracking_uri(uri)
    if mlflow.get_experiment_by_name(name) is None:
        mlflow.create_experiment(name, artifact_location=artifacts)
    mlflow.set_experiment(name)


def train_one_epoch(
    model, loader, augment, loss_fn, opt, sched, scaler, device, amp_dtype, limit_batches: int
) -> dict[str, float]:
    model.train()
    sums: dict[str, float] = {}
    n = 0
    for b, (x, y) in enumerate(loader):
        if limit_batches and b >= limit_batches:
            break
        x, y = x.to(device, non_blocking=True), y.to(device, non_blocking=True)
        x = augment(x).contiguous(memory_format=torch.channels_last)
        with torch.autocast(device.type, dtype=amp_dtype, enabled=amp_dtype is not None):
            parts = loss_fn(model(x), y)
        opt.zero_grad(set_to_none=True)
        scaler.scale(parts["total"]).backward()
        scaler.step(opt)
        scaler.update()
        sched.step()
        for k, v in parts.items():
            sums[k] = sums.get(k, 0.0) + v.item()
        n += 1
    return {f"loss/{k}": v / max(n, 1) for k, v in sums.items()}


def run(
    cfg: dict,
    device: torch.device,
    subset: int = 0,
    limit_batches: int = 0,
    runs_dir: Path = RUNS_DIR,
) -> Path:
    seed_everything(cfg["seed"])
    taxo = load_taxonomy()
    labels = LabelSpace.from_taxonomy(taxo)
    index_path = resolve(cfg["data"]["index"])
    df = load_index(index_path, ["train", "val"], cfg["data"]["sources"])
    train_df, val_df = (df[df["split"] == s].reset_index(drop=True) for s in ("train", "val"))
    xd_df = load_index(index_path, [XDOMAIN])  # PlantDoc: never a training source
    if subset:
        train_df = stratified_subset(train_df, subset, cfg["seed"])
        val_df = stratified_subset(val_df, max(subset // 4, 1), cfg["seed"])
        if len(xd_df):
            xd_df = stratified_subset(xd_df, max(subset // 4, 1), cfg["seed"])
    log.info(
        "train %d images, val %d images, %s %d images",
        len(train_df), len(val_df), XDOMAIN, len(xd_df),
    )  # fmt: skip

    bg_paster = make_bg_paster(cfg, train_df)
    train_loader = make_loader(train_df, labels, cfg, train=True, bg_paster=bg_paster)
    eval_loaders = {"val": make_loader(val_df, labels, cfg, train=False)}
    if len(xd_df):
        eval_loaders[XDOMAIN] = make_loader(xd_df, labels, cfg, train=False)

    # Per-pixel augmentations and normalization by batch on the device (docs/03 §3.1).
    augment = BatchAugment(cfg["augment"]["level"], cfg["augment"].get("grey_card", 0.3)).to(device)
    model = build_model(cfg, labels.sizes()).to(device, memory_format=torch.channels_last)
    torch.backends.cudnn.benchmark = device.type == "cuda"  # fixed input size
    o, t = cfg["optim"], cfg["train"]
    opt = torch.optim.AdamW(model.param_groups(o["lr_head"], o["lr_backbone"], o["weight_decay"]))
    steps = min(limit_batches, len(train_loader)) if limit_batches else len(train_loader)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, warmup_cosine(t["warmup_epochs"] * steps, t["epochs"] * steps)
    )
    use_amp = t["amp"] and device.type == "cuda"
    amp_dtype = torch.float16 if use_amp else None
    scaler = torch.amp.GradScaler(device.type, enabled=use_amp)
    loss_fn = MultiHeadLoss(cfg["loss"])

    setup_mlflow(cfg)
    with mlflow.start_run() as active:
        run_dir = runs_dir / active.info.run_id
        mlflow.log_params(flatten(cfg))
        mlflow.log_params(
            {
                "taxonomy_version": taxo.version,
                "index_sha256": file_sha256(index_path),
                "git_commit": git_commit(),
                "n_train": len(train_df),
                "n_val": len(val_df),
                "n_val_xdomain": len(xd_df),
                "subset": subset,
                "limit_batches": limit_batches,
                "device": str(device),
                **background_params(cfg, bg_paster),
            }
        )
        mlflow.log_dict(cfg, "config.yaml")

        select_split, select = selection(cfg, XDOMAIN in eval_loaders)
        mlflow.log_param("select_split_effective", select_split)
        key = f"{select_split}/{select}"
        best = -math.inf
        for epoch in range(t["epochs"]):
            frozen = epoch < t["freeze_epochs"]
            model.set_backbone_trainable(not frozen)
            losses = train_one_epoch(
                model,
                train_loader,
                augment,
                loss_fn,
                opt,
                sched,
                scaler,
                device,
                amp_dtype,
                limit_batches,
            )
            metrics = dict(losses)
            for name, loader in eval_loaders.items():
                preds = collect_predictions(model, loader, device, limit_batches)
                metrics.update(
                    {f"{name}/{k}": v for k, v in compute_metrics(preds, labels).items()}
                )
            metrics["lr/head"] = opt.param_groups[2]["lr"]
            mlflow.log_metrics(metrics, step=epoch)
            score = metrics.get(key, float("nan"))
            log.info(
                "epoch %d%s  loss %.3f  %s %.4f  val classe f1 %.4f",
                epoch,
                " (backbone gelé)" if frozen else "",
                losses.get("loss/total", float("nan")),
                key,
                score,
                metrics.get("val/classe/f1_macro", float("nan")),
            )
            if score > best:  # a nan score never wins
                best = score
                save_checkpoint(
                    run_dir / "best.pt", model, cfg, labels, epoch=epoch, metrics=metrics
                )
        save_checkpoint(run_dir / "last.pt", model, cfg, labels, epoch=t["epochs"] - 1)
        if not (run_dir / "best.pt").exists():  # score nan at every epoch
            log.warning("%s jamais défini : best.pt = dernière epoch", key)
            save_checkpoint(run_dir / "best.pt", model, cfg, labels, epoch=t["epochs"] - 1)
        if math.isfinite(best):
            mlflow.log_metric(f"best_{key}", best)
        mlflow.log_artifact(str(run_dir / "best.pt"), "checkpoints")
    log.info("run %s, meilleur %s = %.4f -> %s", active.info.run_id, key, best, run_dir)
    return run_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--set", nargs="*", default=[], metavar="CLE=VALEUR")
    parser.add_argument("--device", default=None)
    parser.add_argument("--subset", type=int, default=0, help="nb d'images train (smoke test)")
    parser.add_argument("--limit-batches", type=int, default=0, help="batches max par epoch")
    parser.add_argument("--seeds", type=int, nargs="+", help="un run par graine (docs/18 V3)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    cfg = apply_overrides(load_config(args.config), args.set)
    device = pick_device(args.device)
    run_dirs = [
        run(c, device, args.subset, args.limit_batches) for c in seed_configs(cfg, args.seeds)
    ]
    if len(run_dirs) > 1:  # to list under the ablation's name in reports/ablations.json
        log.info("runs : %s", " ".join(d.name for d in run_dirs))


if __name__ == "__main__":
    main()
