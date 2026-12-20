"""Greenhouse labeling loop (docs/18 V11, docs/15 C2, docs/05 §5): archive -> Label Studio ->
retraining sets, every step logged in `data/serre/journal.jsonl` (vision.labeling.journal).

    # 1. Uncertain captures of the archive -> pre-annotated Label Studio tasks (active_learning)
    python -m vision.labeling.serre_loop selectionner --archive edge/archive [--days 7] [--k 50]
    # Labeling interface of the project: boxes + taxonomy classe per box (optional)
    python -m vision.labeling.serre_loop interface [--especes tomate,poivron] > interface.xml
    # 2. Label Studio JSON export -> data/serre/
    python -m vision.labeling.serre_loop importer export.json --archive edge/archive
    # 3. Retraining sets: data/yolo/ with the greenhouse images, data/index.parquet with the crops
    python -m vision.labeling.serre_loop construire [--pv-per-class 40] [--sans-index]

Make: `serre-selection`, `serre-import EXPORT=…`, `serre-dataset`.

`importer` copies each annotated capture out of the archive (a 7-day circular buffer) and
writes, under data/serre/:
    images/<image_id>.jpg
    annotations.json   one task per image (last annotation), URL /data/local-files/?d=serre/…,
                       `data.split`: the input of `build_yolo_dataset --extra-labels`
    crops/<split>/<espece>/<etat>/<nom>/<image_id>_<i>.jpg   boxes with a `classe` choice
                       (margin 0.1, as edge/vision/pipeline.py), read by build_index (`serre`)
The split is drawn per (camera, day) group (consecutive captures are near-duplicates) from
`--fractions`, then frozen in the journal: an image or a group never changes split, so the
greenhouse test set stays fixed from one model to the next (docs/05 §5). For the first ~300
captures of docs/15 C2 (1/3 tuning, 2/3 final test): `--fractions val=1,test=2`.
Retraining the classifier on the crops: `SET data.sources=[plantvillage,ccmt,serre]`.
"""

import argparse
import hashlib
import json
import logging
import shutil
import sys
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2

from vision.datasets.build_index import DATA_DIR
from vision.labeling import active_learning as al
from vision.labeling import journal as jr
from vision.labeling.label_studio import (
    TO_NAME,
    label_config,
    last_annotation,
    local_path,
    task_regions,
)
from vision.labeling.yolo_format import CLASSES, SPLITS, crop, from_yolo

log = logging.getLogger(__name__)

SERRE = "serre"
ANNOTATIONS = "annotations.json"
JOURNAL = "journal.jsonl"
MARGIN = 0.1  # crop margin of the deployed pipeline (edge/vision/pipeline.py)
DEFAULT_FRACTIONS = "train=0.5,val=0.2,test=0.3"


def parse_fractions(text: str) -> list[tuple[str, float]]:
    """`train=0.5,val=0.2,test=0.3` -> normalized [(split, fraction)]."""
    out = []
    for part in text.split(","):
        split, _, value = part.partition("=")
        if split.strip() not in SPLITS:
            raise ValueError(f"split inconnu {split!r} (attendu : {', '.join(SPLITS)})")
        out.append((split.strip(), float(value)))
    total = sum(f for _, f in out)
    if total <= 0:
        raise ValueError(f"fractions nulles : {text!r}")
    return [(s, f / total) for s, f in out]


def group_of(camera: str, ts: str | None) -> str:
    """Near-duplicate group of a capture: camera and day."""
    return f"{camera}/{(ts or '')[:10]}"


def draw_split(group: str, fractions: Sequence[tuple[str, float]]) -> str:
    """Deterministic split of a group (crc32 of its name mapped to [0, 1))."""
    u, acc = zlib.crc32(group.encode()) / 2**32, 0.0
    for split, f in fractions:
        acc += f
        if u < acc:
            return split
    return fractions[-1][0]


@dataclass
class ImportReport:
    annotees: list[str] = field(default_factory=list)  # new or corrected annotations
    inchangees: int = 0
    annulees: list[str] = field(default_factory=list)
    en_attente: int = 0
    introuvables: list[str] = field(default_factory=list)
    boites: int = 0
    crops: int = 0
    splits: dict[str, str] = field(default_factory=dict)  # image_id -> split


def _fingerprint(ann: dict) -> str:
    return hashlib.sha1(json.dumps(ann["result"], sort_keys=True).encode()).hexdigest()[:12]


def _source_image(task: dict, image_id: str, archive: Path, ls_root: Path) -> Path | None:
    path = local_path(task["data"][TO_NAME], ls_root)
    if path.exists():
        return path
    found = sorted(archive.rglob(f"{image_id}.jpg")) if archive.exists() else []
    return found[0] if found else None


def _write_crops(
    img_path: Path, image_id: str, regions, split: str, crops_dir: Path, taxo_classes: set[str]
) -> int:
    for old in crops_dir.glob(f"*/*/*/*/{image_id}_*.jpg"):  # corrected annotation
        old.unlink()
    img = cv2.imread(str(img_path))
    if img is None:
        return 0
    h, w = img.shape[:2]
    n = 0
    for i, (box, classe) in enumerate(regions):
        if classe is None:
            continue
        if classe not in taxo_classes:
            log.warning("%s : classe %r absente de la taxonomie, crop ignoré", image_id, classe)
            continue
        dst = crops_dir / split / classe / f"{image_id}_{i}.jpg"
        dst.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(dst), crop(img, from_yolo(box, w, h)[1], MARGIN))
        n += 1
    return n


def importer(
    export_json: Path, archive: Path, data_dir: Path = DATA_DIR, ls_root: Path | None = None,
    fractions: str = DEFAULT_FRACTIONS, journal: Path | None = None, now: datetime | None = None,
) -> ImportReport:  # fmt: skip
    """Label Studio JSON export -> data/serre/ (images, annotations.json, crops), journaled.

    ls_root: LOCAL_FILES_DOCUMENT_ROOT of the tasks (default: parent of the archive, for
    `--url-prefix /data/local-files/?d=archive/`); a capture is otherwise found by image_id.
    """
    from vision.datasets.taxonomy import load_taxonomy

    serre = data_dir / SERRE
    journal = journal or serre / JOURNAL
    ls_root = ls_root or archive.parent
    fracs = parse_fractions(fractions)
    taxo_classes = set(load_taxonomy().classes)
    events = jr.read(journal)
    done = jr.last_by_image(events, "annotation")
    cancelled = jr.image_ids(events, "annulee")
    frozen = {e["groupe"]: e["split"] for e in done.values()}
    ann_path = serre / ANNOTATIONS
    tasks = {t["data"]["image_id"]: t for t in json.loads(ann_path.read_text())} if (
        ann_path.exists()) else {}  # fmt: skip

    rep, new_events = ImportReport(), []
    for task in json.loads(Path(export_json).read_text(encoding="utf-8")):
        data = task["data"]
        image_id = data.get("image_id") or Path(local_path(data[TO_NAME], ls_root)).stem
        ann = last_annotation(task)
        if ann is None:
            if task.get("annotations") and image_id not in cancelled | set(done):
                rep.annulees.append(image_id)
                new_events.append({"evenement": "annulee", "image_id": image_id,
                                   "export": Path(export_json).name})  # fmt: skip
            elif not task.get("annotations"):
                rep.en_attente += 1
            continue
        src = _source_image(task, image_id, archive, ls_root)
        dst = serre / "images" / f"{image_id}.jpg"
        if src is None and not dst.exists():
            log.warning("%s : image introuvable (archive purgée ?)", image_id)
            rep.introuvables.append(image_id)
            continue
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        camera = data.get("camera", "inconnue")
        group = group_of(camera, data.get("ts"))
        prev = done.get(image_id)
        split = prev["split"] if prev else frozen.setdefault(group, draw_split(group, fracs))
        rep.splits[image_id] = split
        regions = task_regions(task, CLASSES)
        rep.boites += len(regions)
        tasks[image_id] = {
            "data": {TO_NAME: f"/data/local-files/?d={dst.relative_to(data_dir).as_posix()}",
                     "image_id": image_id, "camera": camera, "ts": data.get("ts"),
                     "split": split},
            "annotations": [ann],
        }  # fmt: skip
        fp = _fingerprint(ann)
        if prev and prev.get("empreinte") == fp:
            rep.inchangees += 1
            continue
        n_crops = _write_crops(dst, image_id, regions, split, serre / "crops", taxo_classes)
        rep.crops += n_crops
        rep.annotees.append(image_id)
        new_events.append({
            "evenement": "annotation", "image_id": image_id, "camera": camera,
            "ts": data.get("ts"), "groupe": group, "split": split, "boites": len(regions),
            "crops": n_crops, "classes": sorted({c for _, c in regions if c}),
            "annotateur": ann.get("completed_by"), "empreinte": fp,
            "export": Path(export_json).name,
        })  # fmt: skip
    if tasks:
        ann_path.parent.mkdir(parents=True, exist_ok=True)
        ann_path.write_text(json.dumps([tasks[k] for k in sorted(tasks)], indent=1,
                                       ensure_ascii=False))  # fmt: skip
    jr.append(journal, new_events, now)
    return rep


def construire(
    data_dir: Path = DATA_DIR, out: Path | None = None, pv_per_class: int = 40, workers: int = 1,
    extra: Sequence[Path] = (), index: bool = True,
):  # fmt: skip
    """data/yolo/ with data/serre/annotations.json (+ extra exports), then data/index.parquet."""
    from vision.datasets import build_index as bi
    from vision.labeling import build_yolo_dataset as byd

    exports = [p for p in [data_dir / SERRE / ANNOTATIONS, *extra] if p.exists()]
    manifest = byd.build(data_dir, out or data_dir / byd.OUT_NAME, pv_per_class, workers, exports)
    df = bi.run(data_dir, workers)[0] if index else None
    return manifest, df


def interface(especes: Sequence[str] = ()) -> str:
    from vision.datasets.taxonomy import load_taxonomy

    classes = sorted(load_taxonomy().classes)
    if especes:
        classes = [c for c in classes if c.split("/")[0] in especes]
    return label_config(CLASSES, classes)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--journal", type=Path, default=None, help="défaut : data/serre/journal")
    sub = parser.add_subparsers(dest="etape", required=True)
    p_sel = sub.add_parser("selectionner", help="captures incertaines -> tâches Label Studio")
    p_sel.add_argument("--archive", type=Path, default=al.ROOT / "edge" / "archive")
    p_sel.add_argument("--days", type=float, default=7, help="fenêtre (0 : toute l'archive)")
    p_sel.add_argument("--k", type=int, default=50)
    p_sel.add_argument("--out-dir", type=Path, default=al.OUT_DIR)
    p_sel.add_argument("--url-prefix", default="/data/local-files/?d=archive/",
                       help="LOCAL_FILES_DOCUMENT_ROOT = parent de l'archive")  # fmt: skip
    p_int = sub.add_parser("interface", help="XML de l'interface Label Studio")
    p_int.add_argument("--especes", default="", help="ex. tomate,poivron (défaut : toutes)")
    p_imp = sub.add_parser("importer", help="export JSON Label Studio -> data/serre/")
    p_imp.add_argument("export", type=Path)
    p_imp.add_argument("--archive", type=Path, default=al.ROOT / "edge" / "archive")
    p_imp.add_argument("--ls-root", type=Path, default=None, help="défaut : parent de l'archive")
    p_imp.add_argument("--fractions", default=DEFAULT_FRACTIONS)
    p_bld = sub.add_parser("construire", help="data/yolo/ et data/index.parquet")
    p_bld.add_argument("--out", type=Path, default=None)
    p_bld.add_argument("--pv-per-class", type=int, default=40)
    p_bld.add_argument("--workers", type=int, default=1)
    p_bld.add_argument("--extra-labels", type=Path, nargs="*", default=[])
    p_bld.add_argument("--sans-index", action="store_true", help="data/yolo/ seulement")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    journal = args.journal or args.data_dir / SERRE / JOURNAL

    if args.etape == "selectionner":
        out, selected = al.run(args.archive, args.out_dir, args.days, args.k, args.url_prefix,
                               journal)  # fmt: skip
        print(f"{len(selected)} tâches -> {out}" if out else "aucune capture à annoter")
    elif args.etape == "interface":
        sys.stdout.write(interface([e for e in args.especes.split(",") if e]))
    elif args.etape == "importer":
        rep = importer(args.export, args.archive, args.data_dir, args.ls_root, args.fractions,
                       journal)  # fmt: skip
        print(
            f"{len(rep.annotees)} annotées (nouvelles ou corrigées), {rep.inchangees} "
            f"inchangées, {len(rep.annulees)} annulées, {rep.en_attente} en attente, "
            f"{len(rep.introuvables)} introuvables ; {rep.boites} boîtes, {rep.crops} crops"
        )
    else:
        manifest, df = construire(args.data_dir, args.out, args.pv_per_class, args.workers,
                                  args.extra_labels, not args.sans_index)  # fmt: skip
        n = int((manifest["source"] == SERRE).sum())
        print(f"data/yolo : {len(manifest)} images dont {n} de serre")
        if df is not None:
            print(f"index : {len(df)} images dont {int((df['source'] == SERRE).sum())} de serre")


if __name__ == "__main__":
    main()
