"""Variance of the ablations (docs/18 V3): several seeds per ablation, bootstrap interval,
an ablation kept only if its interval does not overlap the base's. Fake runs, no training."""

import json
import math

import pytest

from vision.eval.ablation_report import (
    add_run,
    bootstrap_ci,
    load_registry,
    phase1_markdown,
    run_ids,
    save_registry,
    verdict,
)


def _write_run(reports_dir, run_id, auroc, f1=0.99, recall=0.9):
    d = reports_dir / run_id
    d.mkdir(parents=True)
    results = {
        "test": {"all": {"sante/f1_macro": f1}},
        "test_xdomain": {"all": {"sante/auroc": auroc, "sante/recall_anormal": recall}},
    }
    (d / "metrics.json").write_text(json.dumps({"results": results}))


def _fake(reports_dir, ablations: dict[str, list[float]]) -> dict[str, list[str]]:
    registry = {}
    for name, aurocs in ablations.items():
        for k, auroc in enumerate(aurocs):
            run_id = f"{name[0].lower()}{k}" + "0" * 10
            _write_run(reports_dir, run_id, auroc)
            add_run(registry, name, run_id)
    return registry


def _decision_rows(text: str) -> dict[str, str]:
    section = text.split("## Variance et décision")[1].split("## Critères")[0]
    rows = [r.split("|") for r in section.splitlines() if r.startswith("| ") and "---" not in r]
    return {r[1].strip(): r[5].strip() for r in rows[1:]}


def test_bootstrap_ci_brackets_the_mean_and_is_reproducible():
    mean, lo, hi = bootstrap_ci([0.80, 0.82, 0.84])
    assert mean == pytest.approx(0.82)
    assert 0.80 <= lo < mean < hi <= 0.84
    assert bootstrap_ci([0.80, 0.82, 0.84]) == (mean, lo, hi)  # fixed seed
    assert bootstrap_ci([0.7]) == (0.7, 0.7, 0.7)
    assert bootstrap_ci([0.7, math.nan]) == (0.7, 0.7, 0.7)  # NaN dropped
    assert all(math.isnan(x) for x in bootstrap_ci([]))
    wide = bootstrap_ci([0.6, 0.82, 0.99])
    assert wide[2] - wide[1] > hi - lo  # more spread, wider interval


def test_verdict_requires_non_overlapping_intervals():
    base = (0.80, 0.79, 0.81)
    assert verdict((0.85, 0.84, 0.86), base, 3, 3) == "✅ retenue"
    assert verdict((0.82, 0.80, 0.84), base, 3, 3).startswith("non retenue")
    assert verdict((0.70, 0.69, 0.71), base, 3, 3) == "❌ dégradation"
    assert verdict((0.85, 0.85, 0.85), base, 1, 3).startswith("non décidable")
    # ECE: lower is better
    assert verdict((0.05, 0.04, 0.06), (0.1, 0.09, 0.11), 3, 3, True) == "✅ retenue"
    assert verdict((0.85, math.nan, math.nan), base, 3, 3).startswith("non décidable")


def test_registry_accepts_one_run_or_one_per_seed(tmp_path):
    registry = {"A_baseline": "r1"}
    add_run(registry, "A_baseline", "r2")
    add_run(registry, "A_baseline", "r2")  # no duplicate
    add_run(registry, "B_strong_aug", "r3")
    assert registry == {"A_baseline": ["r1", "r2"], "B_strong_aug": "r3"}
    assert run_ids("r3") == ["r3"] and run_ids(["r1", "r2"]) == ["r1", "r2"]
    save_registry(registry, tmp_path / "ablations.json")
    assert load_registry(tmp_path / "ablations.json") == registry


def test_report_keeps_only_ablations_clear_of_the_base(tmp_path):
    registry = _fake(
        tmp_path,
        {
            "A_baseline": [0.80, 0.81, 0.79],
            "B_strong_aug": [0.86, 0.87, 0.88],  # clearly better: kept
            "C_background": [0.79, 0.83, 0.81],  # within the noise: not kept
            "D_ccmt": [0.70, 0.71, 0.69],  # worse
            "E_convnext": [0.95],  # a single seed: undecidable
        },
    )
    registry["C_background"].append("absent0000")  # run without evaluation
    text = phase1_markdown(registry, tmp_path)
    assert _decision_rows(text) == {
        "A_baseline": "base",
        "B_strong_aug": "✅ retenue",
        "C_background": "non retenue (IC recouvre la base)",
        "D_ccmt": "❌ dégradation",
        "E_convnext": "non décidable (moins de 2 graines)",
    }
    # main table: mean ± sd over the seeds, the run without metrics.json listed as missing
    assert "| B_strong_aug | `b0000000`, `b1000000`, `b2000000` | 3 |" in text
    assert "0.870 ± 0.010" in text
    assert "| C_background | " in text and "C_background (absent0000)" in text
    assert "| E_convnext | 1 | 0.950 | — |" in text


def test_report_without_base_or_with_another_base(tmp_path):
    registry = _fake(tmp_path, {"B_strong_aug": [0.86, 0.87], "C_background": [0.90, 0.91]})
    assert set(_decision_rows(phase1_markdown(registry, tmp_path)).values()) == {
        "non décidable (base absente)"
    }
    rows = _decision_rows(phase1_markdown(registry, tmp_path, base="B_strong_aug"))
    assert rows == {"B_strong_aug": "base", "C_background": "✅ retenue"}


def test_seed_configs():
    pytest.importorskip("torch")
    pytest.importorskip("mlflow")
    from vision.train.train_classifier import seed_configs

    cfg = {"seed": 42, "train": {"epochs": 2}}
    assert seed_configs(cfg) == [cfg]
    runs = seed_configs(cfg, [1, 2, 2, 3])
    assert [c["seed"] for c in runs] == [1, 2, 3] and runs[0]["train"] == cfg["train"]
    listed = seed_configs({**cfg, "seeds": [7, 8]})
    assert [c["seed"] for c in listed] == [7, 8] and all("seeds" not in c for c in listed)
    assert [c["seed"] for c in seed_configs({**cfg, "seeds": [7, 8]}, [9])] == [9]
