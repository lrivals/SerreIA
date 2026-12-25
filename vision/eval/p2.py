"""Protocol P2 of docs/24 §4: per image decision rule of the two stages (lot L3).

python -m vision.eval.p2 --detector runs/<yolo>/best.pt --classifier <clf_run> [--device cpu]

Order fixed before the measure (docs/24 P2, docs/15 §4):
1. detection and calibrated classification (runs/<clf_run>/temperature.json) of PlantDoc val,
   the PlantDoc TRAIN scenes put in `val` by build_yolo_dataset;
2. on val only, for each variant (without crop filter, then with the filter suggested on
   val), decision_search.choose_rule: the lowest threshold under 0.15 false alarms, the
   simplest rule keeping a recall >= 0.90;
3. variant kept: one reaching both targets on val; the filter only if it raises the val
   recall and sets aside at most 20 % of the crops (notebook 05), the variant without filter
   otherwise;
4. ARRÊT when no variant reaches both targets on val: PlantDoc TEST is not opened;
5. otherwise one measure on PlantDoc TEST with the kept rule: image false alarms and recall,
   bootstrap interval over images (1 000 draws). SUCCÈS when false alarms <= 0.15 and recall
   >= 0.90 on TEST, ÉCHEC otherwise; the `decision:` block is proposed for edge/config.yaml
   (copied by the maintainer).

Apart, to tell the detector from the classifier: mAP@0.5 of the detector on PlantDoc only
(val and test lists of data/yolo, measured only when TEST is opened), and the ground truth
boxes classified with the same rule (on val, and on TEST only when TEST is opened). A filter
variant setting aside more than 20 % of the crops is never kept, even when it alone reaches
both targets (ARRÊT then). Writes reports/<clf_run>/p2.json and p2.md.
"""

import argparse
import json
import logging
import math
from collections.abc import Sequence
from pathlib import Path

from common.decision import CropFilter, DecisionRule, load_decision, rule_yaml
from vision.eval import decision_search as ds
from vision.eval import two_stage as ts

log = logging.getLogger(__name__)

FP_MAX = ds.FP_MAX
RECALL_MIN = ds.RECALL_MIN
PART_ECARTES_MAX = 0.20  # a filter setting aside more crops is not kept (notebook 05)
N_BOOT = 1000
FP, RECALL = "image/faux_positifs_sain", "image/recall_plante_anormale"


def reaches(m: dict, fp_max: float = FP_MAX, recall_min: float = RECALL_MIN) -> bool:
    return m[FP] <= fp_max and m[RECALL] >= recall_min


def variant(
    name: str, scenes: Sequence, results: Sequence, crop_filter: CropFilter
) -> dict:  # fmt: skip
    """Rule chosen on val for stored results already filtered by crop_filter, its val
    metrics and the candidate table."""
    table, rule = ds.choose_rule(scenes, results)
    out = {"nom": name, "filtre": crop_filter, "regle": rule, "table": table, "val": None}
    if rule is not None:
        out["val"] = ts.scene_metrics(scenes, ts.rescore(results, rule))
    return out


def choose_variant(variants: Sequence[dict]) -> dict | None:
    """Step 3: variants[0] is without filter, variants[1:] with one. None: ARRÊT."""
    ok = [v for v in variants if v["val"] is not None and reaches(v["val"])]
    if not ok:
        return None
    best = ok[0] if ok[0] is variants[0] else None
    for v in ok:
        if v is variants[0]:
            continue
        if v["val"]["crops/part_ecartes"] > PART_ECARTES_MAX:
            continue
        if best is None or v["val"][RECALL] > best["val"][RECALL]:
            best = v
    return best


def verdict(test: dict | None) -> str:
    if test is None:
        return "ARRÊT"
    return "SUCCÈS" if reaches(test) else "ÉCHEC"


def _measure(scenes, results, crop_filter: CropFilter, rule: DecisionRule, n_boot: int) -> dict:
    res = ts.apply_crop_filter(scenes, results, crop_filter, rule)
    return {
        **ts.scene_metrics(scenes, res),
        "ic95": ts.bootstrap_ci(scenes, res, n_boot),
        "courbe": ts.sweep(scenes, res, rule),
    }


def run_p2(
    pipeline: ts.TwoStagePipeline, scenes_val: Sequence, load_test, n_boot: int = N_BOOT,
    detector_map: dict | None = None,
) -> dict:  # fmt: skip
    """Steps 1 to 5. load_test() returns the TEST scenes; it is called only when a variant
    reaches both targets on val."""
    _, res_val = ts.evaluate(pipeline, scenes_val)
    _, oracle_val = ts.evaluate(pipeline, scenes_val, oracle=True)
    suggested = ds.suggest_crop_filter(scenes_val, res_val)
    variants = [
        variant("sans filtre", scenes_val, res_val, CropFilter()),
        variant(
            "avec filtre",
            scenes_val,
            ts.apply_crop_filter(scenes_val, res_val, suggested, pipeline.rule),
            suggested,
        ),
    ]
    kept = choose_variant(variants)
    # Rule of the ground truth boxes on val: the kept one, else the one without filter.
    ref = kept or variants[0]
    report = {
        "n_val": len(scenes_val),
        "variantes": [
            {
                "nom": v["nom"],
                "filtre": v["filtre"].model_dump(),
                "regle": v["regle"].model_dump() if v["regle"] else None,
                "val": v["val"],
                "candidats": v["table"].to_dict("records"),
            }
            for v in variants
        ],
        "retenue": kept["nom"] if kept else None,
        "test": None,
        "oracle": {},
        "detecteur": detector_map,
    }
    if ref["regle"] is not None:
        report["oracle"]["val"] = _measure(
            scenes_val, oracle_val, ref["filtre"], ref["regle"], n_boot
        )
    if kept is not None:
        scenes_test = load_test()
        _, res_test = ts.evaluate(pipeline, scenes_test)
        _, oracle_test = ts.evaluate(pipeline, scenes_test, oracle=True)
        report["n_test"] = len(scenes_test)
        report["test"] = _measure(scenes_test, res_test, kept["filtre"], kept["regle"], n_boot)
        report["oracle"]["test"] = _measure(
            scenes_test, oracle_test, kept["filtre"], kept["regle"], n_boot
        )
        report["bloc_edge_config"] = rule_yaml(kept["regle"], kept["filtre"])
    report["verdict"] = verdict(report["test"])
    return report


def _f(v) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.3f}"


def _ci(m: dict, k: str) -> str:
    lo, hi = m["ic95"][k]
    return f"{_f(m[k])} [{_f(lo)} ; {_f(hi)}]"


def p2_markdown(r: dict) -> str:
    lines = [
        "# Protocole P2 (docs/24 §4)\n",
        f"Règle choisie sur PlantDoc val ({r['n_val']} scènes), cibles faux positifs image ≤ "
        f"{FP_MAX:.2f} et rappel image ≥ {RECALL_MIN:.2f}.\n",
        "| variante | règle | seuil | rappel val | faux positifs val | crops écartés val |",
        "|---|---|---|---|---|---|",
    ]
    for v in r["variantes"]:
        g, m = v["regle"], v["val"]
        if g is None:
            lines.append(
                f"| {v['nom']} | aucune sous {FP_MAX:.2f} de faux positifs | — | — | — | — |"
            )
            continue
        lines.append(
            f"| {v['nom']} | {g['agregation']} | {_f(g['seuil'])} | {_f(m[RECALL])} "
            f"| {_f(m[FP])} | {_f(m['crops/part_ecartes'])} |"
        )
    lines.append(f"\nVariante retenue : {r['retenue'] or 'aucune'}.\n")
    t = r["test"]
    if t is None:
        lines.append(
            "PlantDoc TEST non ouvert : aucune variante n'atteint les deux cibles sur val.\n"
        )
    else:
        lines += [
            f"Mesure unique sur PlantDoc TEST ({r['n_test']} images, dont "
            f"{t['n_images_saines']} saines), IC à 95 % par bootstrap sur les images :\n",
        ]
    lines += ["| jeu | faux positifs image | rappel image | crops écartés |", "|---|---|---|---|"]
    if t is not None:
        lines.append(
            f"| TEST, détecteur | {_ci(t, FP)} | {_ci(t, RECALL)} | {_f(t['crops/part_ecartes'])} |"
        )
    for name, m in r["oracle"].items():
        lines.append(
            f"| {name}, boîtes de vérité | {_ci(m, FP)} | {_ci(m, RECALL)} "
            f"| {_f(m['crops/part_ecartes'])} |"
        )
    d = r.get("detecteur") or {}
    if d:
        lines.append(
            f"\nDétecteur, mAP@0.5 PlantDoc seule : val {_f(d.get('val_plantdoc/mAP50'))}, "
            f"test {_f(d.get('test_plantdoc/mAP50'))}.\n"
        )
    lines.append(f"\n**Verdict P2 : {r['verdict']}**.\n")
    if r.get("bloc_edge_config"):
        head = (
            "Bloc proposé pour `edge/config.yaml` (recopie par le mainteneur) :\n"
            if r["verdict"] == "SUCCÈS"
            else "Règle retenue sur val, **à ne pas reporter** dans `edge/config.yaml` "
            "(docs/24 P2 : seulement en cas de succès sur TEST) :\n"
        )
        lines += [
            head,
            "```yaml",
            r["bloc_edge_config"].rstrip(),
            "```\n",
        ]
    return "\n".join(lines)


def _no_nan(o):
    """NaN -> None, recursively, for strict JSON readers."""
    if isinstance(o, float) and math.isnan(o):
        return None
    if isinstance(o, dict):
        return {k: _no_nan(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [_no_nan(v) for v in o]
    return o


def _json_default(o):
    if hasattr(o, "model_dump"):
        return o.model_dump()
    raise TypeError(type(o))


def main() -> None:
    from vision.datasets.build_index import DATA_DIR
    from vision.labeling.build_yolo_dataset import OUT_NAME
    from vision.train.train_classifier import RUNS_DIR, pick_device
    from vision.train.train_yolo import evaluate_detector

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--detector", type=Path, required=True, help="best.pt YOLO")
    parser.add_argument("--classifier", required=True, help="run MLflow ou chemin de best.pt")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--margin", type=float, default=0.1)
    parser.add_argument("--n-boot", type=int, default=N_BOOT)
    parser.add_argument("--device", default=None)
    parser.add_argument("--sans-map", action="store_true", help="ne mesure pas la mAP")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    ckpt = Path(args.classifier)
    if not ckpt.exists():
        ckpt = RUNS_DIR / args.classifier / "best.pt"
    device = pick_device(args.device)
    rule, _ = load_decision(ts.EDGE_CONFIG)  # the rule does not change what is classified
    pipeline = ts.TwoStagePipeline(
        ts.YoloDetector(args.detector, args.conf, device=str(device)),
        ts.CropClassifier(ckpt, device),
        args.margin,
        rule,
    )
    report = run_p2(
        pipeline,
        ts.plantdoc_val_scenes(args.data_dir),
        lambda: ts.plantdoc_scenes(args.data_dir, "test"),
        args.n_boot,
    )
    # After the rule, and only once TEST is opened: Ultralytics evaluates val and test together.
    # A failure here does not lose the measure.
    if not args.sans_map and report["test"] is not None:
        try:
            m = evaluate_detector(
                args.detector, args.data_dir / OUT_NAME / "data.yaml", device=str(device),
                project=RUNS_DIR / "ultralytics", name=f"{args.detector.parent.name}_p2",
            )  # fmt: skip
            report["detecteur"] = {k: v for k, v in m.items() if "plantdoc" in k}
        except Exception as e:  # noqa: BLE001
            log.exception("mAP du détecteur non mesurée")
            report["detecteur"] = {"erreur": repr(e)}
    report |= {"detecteur_ckpt": str(args.detector), "classifieur_ckpt": str(ckpt)}
    out = ts.REPORTS_DIR / ckpt.parent.name
    out.mkdir(parents=True, exist_ok=True)
    (out / "p2.json").write_text(
        json.dumps(_no_nan(report), indent=1, ensure_ascii=False, default=_json_default,
                   allow_nan=False)
    )  # fmt: skip
    (out / "p2.md").write_text(p2_markdown(report), encoding="utf-8")
    print(p2_markdown(report))
    log.info("-> %s", out / "p2.md")


if __name__ == "__main__":
    main()
