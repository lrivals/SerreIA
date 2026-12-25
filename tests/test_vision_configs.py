"""Every config of configs/ loads and builds its pipeline without data (docs/18 V1).

Nothing is trained: the classifier configs go as far as the transforms, the batch augmentation,
the background paster, the loss, the model (random weights) and the optimizer; the YOLO configs
are checked against Ultralytics' own argument list.
"""

import logging

import pandas as pd
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("timm")
pytest.importorskip("albumentations")

from vision.datasets.augment import LEVELS, BackgroundPaster, build_transform  # noqa: E402
from vision.datasets.batch_augment import BatchAugment  # noqa: E402
from vision.datasets.taxonomy import SOURCES  # noqa: E402
from vision.models.multihead import build_model  # noqa: E402
from vision.train.config import ROOT, apply_overrides, load_config  # noqa: E402

CONFIGS = ROOT / "configs"
ALL = sorted(CONFIGS.rglob("*.yaml"))
CLASSIFIER = [p for p in ALL if p.name.startswith("clf_") or p.parent.name == "ablations"]
YOLO = [p for p in ALL if p.name.startswith("yolo_")]
SIZES = {"espece": 3, "sante": 2, "classe": 5}  # model built without the taxonomy
NO_MASKS = pd.DataFrame({"mask_path": pd.Series([], dtype=object)})

# Keys read by vision.train.train_classifier.run (and its helpers).
CLF_KEYS = {
    "data": ("index", "data_dir", "sources", "size", "num_workers"),
    "augment": ("level", "background"),
    "model": ("backbone",),
    "loss": ("w_classe", "w_espece", "w_sante", "label_smoothing"),
    "optim": ("lr_head", "lr_backbone", "weight_decay"),
    "train": (
        "epochs",
        "freeze_epochs",
        "warmup_epochs",
        "batch_size",
        "amp",
        "select_split",
        "select_metric",
    ),
    "mlflow": ("tracking_uri", "experiment"),
}
BG_KEYS = ("enabled", "dir", "p", "p_multi", "extra_leaves", "feather", "harmonize")


def _id(path):
    return str(path.relative_to(CONFIGS))


def test_every_config_is_covered():
    assert CLASSIFIER and YOLO
    assert set(CLASSIFIER) | set(YOLO) == set(ALL), "config sans test : l'ajouter ici"


@pytest.mark.parametrize("path", CLASSIFIER, ids=_id)
def test_classifier_config_builds_without_data(path, caplog):
    from vision.train.train_classifier import MultiHeadLoss, make_bg_paster, warmup_cosine

    cfg = load_config(path)
    assert "_base_" not in cfg and isinstance(cfg["seed"], int)
    for section, keys in CLF_KEYS.items():
        missing = [k for k in keys if k not in cfg.get(section, {})]
        assert not missing, f"{section}.{missing} absent"
    bg = cfg["augment"]["background"]
    assert all(k in bg for k in BG_KEYS)
    assert set(cfg["data"]["sources"]) <= set(SOURCES)
    t = cfg["train"]
    assert 0 <= t["freeze_epochs"] < t["epochs"] and t["warmup_epochs"] < t["epochs"]

    size, level = cfg["data"]["size"], cfg["augment"]["level"]
    assert level in LEVELS
    for lvl in (level, "eval"):
        assert tuple(build_transform(lvl, size)(image=_rgb(size))["image"].shape) == (3, size, size)
    augment = BatchAugment(level, cfg["augment"].get("grey_card", 0.3))
    assert augment(torch.zeros(2, 3, 32, 32, dtype=torch.uint8)).shape == (2, 3, 32, 32)

    # data/backgrounds/ may be absent: the paster is then disabled with a warning, no error.
    with caplog.at_level(logging.WARNING):
        paster = make_bg_paster(cfg, NO_MASKS)
    if not bg["enabled"]:
        assert paster is None
    elif paster is None:
        assert "remplacement de fond DÉSACTIVÉ" in caplog.text
    else:
        assert paster.enabled

    model = build_model(cfg, SIZES, pretrained=False)
    o = cfg["optim"]
    opt = torch.optim.AdamW(model.param_groups(o["lr_head"], o["lr_backbone"], o["weight_decay"]))
    assert warmup_cosine(t["warmup_epochs"] * 10, t["epochs"] * 10)(0) > 0
    assert len(opt.param_groups) == 4
    MultiHeadLoss(cfg["loss"])


def test_main_config_runs_without_backgrounds(tmp_path, caplog):
    """The main config with an empty `dir`: warning and no paster, instead of an error."""
    from vision.train.train_classifier import make_bg_paster

    cfg = apply_overrides(
        load_config(CONFIGS / "clf_effnet_b0.yaml"), [f"augment.background.dir={tmp_path}"]
    )
    assert cfg["augment"]["background"]["enabled"]
    with caplog.at_level(logging.WARNING):
        assert make_bg_paster(cfg, NO_MASKS) is None
    assert str(tmp_path) in caplog.text


def test_disabled_paster_returns_the_image(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        paster = BackgroundPaster(tmp_path / "absent", p=1.0)
    assert not paster.enabled and "absent" in caplog.text
    img, seg = _rgb(16), _rgb(16)
    assert paster(img, seg) is img


@pytest.mark.parametrize("path", YOLO, ids=_id)
def test_yolo_config_is_valid(path):
    pytest.importorskip("ultralytics")
    from ultralytics.cfg import DEFAULT_CFG_DICT

    cfg = load_config(path)
    assert isinstance(cfg["seed"], int)
    assert cfg["model"].endswith(".pt") and cfg["data"].endswith(".yaml")
    assert 0 <= cfg["led_tint"]["p"] <= 1
    assert {"tracking_uri", "experiment"} <= set(cfg["mlflow"])
    # `yolo:` is passed as is to model.train(): every key must be an Ultralytics argument,
    # and model / data / seed / device / project / name are set by train_yolo.run.
    unknown = set(cfg["yolo"]) - set(DEFAULT_CFG_DICT)
    assert not unknown, f"arguments Ultralytics inconnus : {unknown}"
    assert not set(cfg["yolo"]) & {"model", "data", "seed", "device", "project", "name"}


def _rgb(size):
    import numpy as np

    return np.full((size, size, 3), 100, np.uint8)


def test_background_params_name_the_set(tmp_path):
    """Count and manifest hash of the backgrounds logged by a run (docs/24 P3)."""
    import hashlib

    from PIL import Image

    from vision.train.train_classifier import background_params, make_bg_paster

    cfg = apply_overrides(
        load_config(CONFIGS / "clf_effnet_b0.yaml"), [f"augment.background.dir={tmp_path}"]
    )
    assert background_params(cfg, make_bg_paster(cfg, NO_MASKS)) == {
        "background_effective": False,
        "background_n": 0,
        "background_manifest_sha256": "",
    }
    (tmp_path / "serre").mkdir()
    for i in range(3):
        Image.new("RGB", (32, 32), (i, 90, 40)).save(tmp_path / "serre" / f"{i}.jpg")
    paster = make_bg_paster(cfg, NO_MASKS)
    assert background_params(cfg, paster)["background_manifest_sha256"] == ""
    (tmp_path / "manifest.csv").write_text("fichier,sha256\n", encoding="utf-8")
    params = background_params(cfg, paster)
    assert params["background_effective"] and params["background_n"] == 3
    expected = hashlib.sha256(b"fichier,sha256\n").hexdigest()
    assert params["background_manifest_sha256"] == expected
