"""Protocol P3 of docs/24 §4: does background replacement (C) reduce the lab → field gap over the
strong augmentations alone (B)?

Reads the predictions saved by vision.eval.cross_domain_eval (`reports/<run>/xdomain.npz`), no
model and no image needed. For every run the threshold on p_anormal is chosen on val_xdomain at
a recall of 0.90, then applied to test_xdomain. The difference C − B is the mean specificity of
the seeds of C minus that of B, both on the same crops.

Its interval is a percentile bootstrap that replays the whole procedure: each draw resamples the
scenes of both splits (the same scenes for every run: paired comparison), the seeds of each
variant, and chooses the thresholds again.

Verdict, fixed before the runs (docs/24 P3):
- INCOMPLET when a run is missing (fewer than 3 seeds of B or C);
- 5 GRAINES when the standard deviation of B between seeds exceeds 0.03 with fewer than 5 seeds;
- SUCCÈS when the interval of C − B excludes 0 and its mean is >= +0.05;
- ÉCHEC otherwise.

    python -m vision.eval.p3                 # reports/p3_runs.json → reports/p3.md, p3.json
"""

import argparse
import json
import logging
import math
from pathlib import Path

import numpy as np

from vision.datasets.dataset import IGNORE_INDEX
from vision.eval.metrics import ANORMAL, Predictions, expected_calibration_error, rates_at
from vision.eval.p1 import N_BOOT, scene_bootstrap, threshold_at_recall
from vision.eval.temperature import fit_temperature, softmax
from vision.train.config import ROOT

log = logging.getLogger("p3")

REPORTS_DIR = ROOT / "reports"
PREDICTIONS = "xdomain.npz"
SPLITS = ("val_xdomain", "test_xdomain")
BASE, CANDIDATE = "B_strong_aug", "C_background"
RECALL = 0.90
GAIN_MIN = 0.05
STD_MAX = 0.03
SEEDS_MIN, SEEDS_MAX = 3, 5


# --- predictions of a run ---


def save_predictions(
    path: Path, preds: dict[str, Predictions], paths: dict[str, list[str]], classes: list[str],
    communes: list[str],
) -> Path:  # fmt: skip
    """Logits, targets and image paths of the two out of domain splits. The intervals of P3
    cannot be computed from the summary figures of metrics.json."""
    arrays = {"classes": np.array(classes), "communes": np.array(communes)}
    for split in SPLITS:
        pr = preds[split]
        if len(paths[split]) != len(pr.targets):
            raise ValueError(f"{len(paths[split])} chemins pour {len(pr.targets)} crops ({split})")
        arrays[f"{split}/targets"] = pr.targets
        arrays[f"{split}/paths"] = np.array([str(p) for p in paths[split]])
        for head, z in pr.logits.items():
            arrays[f"{split}/logits/{head}"] = z
    tmp = path.with_name(path.name + ".part")
    with tmp.open("wb") as f:
        np.savez_compressed(f, **arrays)
    tmp.replace(path)  # a file that exists is complete (Colab sessions get cut)
    return path


class Run:
    """Saved predictions of one run, reduced to what P3 measures."""

    def __init__(self, path: Path):
        with np.load(path) as z:
            data = {k: z[k] for k in z.files}
        self.paths, self.margin, self.y = {}, {}, {}
        preds = {}
        for split in SPLITS:
            prefix = f"{split}/logits/"
            logits = {k.removeprefix(prefix): v for k, v in data.items() if k.startswith(prefix)}
            preds[split] = pr = Predictions(logits, data[f"{split}/targets"])
            self.paths[split] = data[f"{split}/paths"]
            # Logit margin: same order as p_anormal at any temperature, without its ties at 1.0.
            sante = pr.logits["sante"].astype(np.float64)
            self.margin[split] = sante[:, ANORMAL] - sante[:, 1 - ANORMAL]
            self.y[split] = pr.target("sante")
        val, test = (preds[s] for s in SPLITS)
        self.temperature = fit_temperature(val.logits["sante"], val.target("sante"))
        probs = softmax(test.logits["sante"].astype(np.float64) / self.temperature)
        self.ece = expected_calibration_error(probs, test.target("sante"))
        y = test.target("classe")
        names = data["classes"].tolist()
        known = [names.index(c) for c in data["communes"].tolist()]
        keep = (y != IGNORE_INDEX) & np.isin(y, known)
        hit = test.logits["classe"][keep].argmax(1) == y[keep]
        self.classe = float(hit.mean()) if keep.any() else math.nan

    def rates(self, iv=slice(None), it=slice(None)) -> dict[str, float]:
        """Test recall and specificity at the threshold chosen on val, on the given rows."""
        v, t = SPLITS
        s = threshold_at_recall(self.margin[v][iv], self.y[v][iv], RECALL)
        if math.isnan(s):
            return {"recall": math.nan, "specificite": math.nan}
        return rates_at(self.margin[t][it], self.y[t][it], s)

    def auroc(self) -> float:
        from sklearn.metrics import roc_auc_score

        y = self.y["test_xdomain"]
        both = len(np.unique(y)) == 2
        return float(roc_auc_score(y, self.margin["test_xdomain"])) if both else math.nan


# --- comparison ---


def check_paired(runs: dict[str, Run]) -> None:
    """The comparison is paired: every run must have been evaluated on the same crops."""
    ref_key, ref = next(iter(runs.items()))
    for key, r in runs.items():
        for split in SPLITS:
            if not np.array_equal(r.paths[split], ref.paths[split]):
                raise ValueError(f"{key} et {ref_key} : crops de {split} différents, non appariés")


def difference(base: list[Run], cand: list[Run], n_boot: int = N_BOOT, seed: int = 0):
    """(C − B, low, high) of the mean test specificity at the recall chosen on val."""
    from vision.datasets.build_index import plantdoc_scene

    scenes = [[plantdoc_scene(p) for p in base[0].paths[s]] for s in SPLITS]

    def stat(iv, it, ib, ic):
        def mean(runs, idx):
            spec = {i: runs[i].rates(iv, it)["specificite"] for i in set(idx.tolist())}
            return np.mean([spec[i] for i in idx.tolist()])

        return mean(cand, ic) - mean(base, ib)

    # One group per seed: the seeds are drawn like the scenes, each variant on its own.
    return scene_bootstrap(
        stat, *scenes, list(range(len(base))), list(range(len(cand))), n_boot=n_boot, seed=seed
    )


def _std(values: list[float]) -> float:
    return float(np.std(values, ddof=1)) if len(values) > 1 else math.nan


def verdict(n_base: int, n_cand: int, std_base: float, diff: dict | None) -> tuple[str, str]:
    if min(n_base, n_cand) < SEEDS_MIN or diff is None:
        return "INCOMPLET", f"{n_base} graines de B et {n_cand} de C, il en faut {SEEDS_MIN}"
    if std_base > STD_MAX and min(n_base, n_cand) < SEEDS_MAX:
        return "5 GRAINES", (
            f"écart-type de B entre graines {std_base:.3f} > {STD_MAX} : passer à {SEEDS_MAX} "
            "graines avant de conclure"
        )
    d, lo, hi = diff["valeur"], diff["bas"], diff["haut"]
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return "INCOMPLET", "intervalle de C − B non mesurable"
    missed = []
    if lo <= 0 <= hi:
        missed.append("l'IC de C − B contient 0")
    if d < GAIN_MIN:
        missed.append(f"C − B = {d:+.3f} < +{GAIN_MIN}")
    return ("ÉCHEC", " ; ".join(missed)) if missed else ("SUCCÈS", "les deux critères sont tenus")


def p3_report(state: dict[str, str], reports_dir: Path = REPORTS_DIR, n_boot: int = N_BOOT) -> dict:
    """state: {"C_background/42": run id}, written by notebook 09 (reports/p3_runs.json)."""
    runs, missing = {}, []
    for key, run_id in sorted(state.items()):
        path = reports_dir / run_id / PREDICTIONS
        if path.exists():
            runs[key] = Run(path)
        else:
            missing.append(f"{key} ({run_id})")
    if runs:
        check_paired(runs)
    variants: dict[str, dict] = {}
    for key, r in runs.items():
        v = variants.setdefault(key.split("/")[0], {"graines": [], "runs": []})
        v["graines"].append(key.split("/")[1])
        v["runs"].append(
            {
                "run_id": state[key], **r.rates(), "auroc": r.auroc(), "ece_apres": r.ece,
                "classe": r.classe, "temperature": r.temperature,
            }
        )  # fmt: skip
    groups = {n: [r for k, r in runs.items() if k.split("/")[0] == n] for n in (BASE, CANDIDATE)}
    base, cand = groups[BASE], groups[CANDIDATE]
    diff = None
    if min(len(base), len(cand)) >= SEEDS_MIN:
        diff = dict(zip(("valeur", "bas", "haut"), difference(base, cand, n_boot), strict=True))
    std = _std([r["specificite"] for r in variants.get(BASE, {"runs": []})["runs"]])
    v, why = verdict(len(base), len(cand), std, diff)
    return {
        "verdict": v, "raison": why, "difference": diff, "ecart_type_base": std,
        "variantes": variants, "manquants": missing,
    }  # fmt: skip


COLUMNS = (
    ("spécificité à rappel visé 0,90", "specificite"),
    ("rappel obtenu", "recall"),
    ("AUROC `sante`", "auroc"),
    ("ECE après température", "ece_apres"),
    ("exactitude `classe` (classes communes)", "classe"),
)


def markdown(report: dict) -> str:
    lines = [
        "# P3 — le remplacement de fond réduit-il l'écart labo → terrain ?",
        "",
        f"**Verdict : {report['verdict']}** ({report['raison']}).",
        "",
    ]
    if d := report["difference"]:
        lines += [
            f"C − B, spécificité sur `test_xdomain` : **{d['valeur']:+.3f}** "
            f"[{d['bas']:+.3f} ; {d['haut']:+.3f}] (IC 95 %, bootstrap apparié sur les scènes "
            "et les graines).",
            "",
        ]
    lines += [
        "| variante | graines | " + " | ".join(c for c, _ in COLUMNS) + " |",
        "|---|---" + "|---" * len(COLUMNS) + "|",
    ]
    for name, v in report["variantes"].items():
        cells = []
        for _, k in COLUMNS:
            x = [r[k] for r in v["runs"]]
            cells.append(f"{np.mean(x):.3f}" + (f" ± {_std(x):.3f}" if len(x) > 1 else ""))
        lines.append(f"| {name} | {', '.join(v['graines'])} | " + " | ".join(cells) + " |")
    if report["manquants"]:
        lines += ["", "Prédictions absentes : " + ", ".join(report["manquants"]) + "."]
    lines += [
        "",
        "Méthode et critères fixés avant les runs : docs/24-protocoles-experimentaux.md, P3.",
        "",
    ]
    return "\n".join(lines)


def write_report(reports_dir: Path = REPORTS_DIR, n_boot: int = N_BOOT) -> Path:
    state = json.loads((reports_dir / "p3_runs.json").read_text(encoding="utf-8"))
    report = p3_report(state, reports_dir, n_boot)
    (reports_dir / "p3.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    out = reports_dir / "p3.md"
    out.write_text(markdown(report), encoding="utf-8")
    log.info("%s : %s", report["verdict"], report["raison"])
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reports", type=Path, default=REPORTS_DIR)
    parser.add_argument("--n-boot", type=int, default=N_BOOT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    print(write_report(args.reports, args.n_boot).read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
