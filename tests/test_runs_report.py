"""reports/runs.md: list of the MLflow runs of the PC and Colab stores (docs/18 V8)."""

import sqlite3

import pytest

from tools import runs_report

SCHEMA = """
CREATE TABLE experiments (experiment_id INTEGER PRIMARY KEY, name TEXT, lifecycle_stage TEXT);
CREATE TABLE runs (run_uuid TEXT PRIMARY KEY, name TEXT, status TEXT, start_time INTEGER,
                   end_time INTEGER, lifecycle_stage TEXT, experiment_id INTEGER);
CREATE TABLE params (key TEXT, value TEXT, run_uuid TEXT);
CREATE TABLE latest_metrics (key TEXT, value REAL, timestamp INTEGER, step INTEGER,
                             is_nan INTEGER, run_uuid TEXT);
"""
T0 = 1_766_000_000_000  # 2025-12-17 19:33:20 UTC, in ms


def _store(path, runs):
    """Minimal MLflow SQLite store (the columns read by runs_report)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("INSERT INTO experiments VALUES (1, 'phase1-classifieur', 'active')")
    for run_id, name, start, end, stage, params, metrics in runs:
        con.execute(
            "INSERT INTO runs VALUES (?, ?, 'FINISHED', ?, ?, ?, 1)",
            (run_id, name, start, end, stage),
        )
        con.executemany("INSERT INTO params VALUES (?, ?, ?)", [(*kv, run_id) for kv in params])
        con.executemany(
            "INSERT INTO latest_metrics VALUES (?, ?, 0, 0, ?, ?)",
            [(k, 0.0 if v is None else v, v is None, run_id) for k, v in metrics],
        )
    con.commit()
    con.close()
    return path


CLF = (
    "a" * 32,
    "clf-b0",
    T0,
    T0 + 3_723_000,  # 1 h 02
    "active",
    [
        ("model.backbone", "efficientnet_b0"),
        ("train.epochs", "28"),
        ("index_sha256", "0123456789abcdef0123"),
        ("optim.lr_head", "0.001"),  # not a key parameter
    ],
    [
        ("best_val/sante/f1_macro", 0.97312),
        ("val/sante/f1_macro", 0.95),  # per epoch: not a main metric
        ("test_xdomain/all/sante/recall_anormal", None),  # NaN
        ("test_xdomain/plantdoc/sante/f1_macro", 0.6),  # per source: not shown
    ],
)
YOLO = (
    "b" * 32,
    "yolo|v8n",
    T0 + 86_400_000,
    None,  # still running
    "active",
    [("model", "yolov8n.pt"), ("yolo.imgsz", "640")],
    [("test/mAP50", 0.8123), ("test/recall/leaf", 0.7), ("test_plantdoc/mAP50-95", 0.41)],
)
DELETED = ("c" * 32, "effacé", T0 + 1, T0 + 2, "deleted", [], [("best_val/x", 1.0)])


def test_read_runs(tmp_path):
    db = _store(tmp_path / "mlflow.db", [CLF, YOLO, DELETED])
    runs = runs_report.read_runs(db)
    assert [r.name for r in runs] == ["yolo|v8n", "clf-b0"]  # most recent first, no deleted run
    clf = runs[1]
    assert clf.experiment == "phase1-classifieur" and clf.status == "FINISHED"
    assert clf.params["train.epochs"] == "28"
    assert runs_report.key_params(clf.params) == [
        ("model.backbone", "efficientnet_b0"),
        ("train.epochs", "28"),
        ("index_sha256", "0123456789ab"),
    ]
    main = runs_report.main_metrics(clf.metrics)
    assert [k for k, _ in main] == [
        "best_val/sante/f1_macro",
        "test_xdomain/all/sante/recall_anormal",
    ]
    assert [k for k, _ in runs_report.main_metrics(runs[0].metrics)] == [
        "test/mAP50",
        "test_plantdoc/mAP50-95",
    ]


def test_report_markdown(tmp_path):
    pc = _store(tmp_path / "mlruns" / "mlflow.db", [CLF, YOLO])
    colab = tmp_path / "mlruns" / "colab" / "mlflow.db"  # not harvested yet
    md = runs_report.report({"PC": pc, "Colab": colab}, today="20/12/2026")
    assert md.startswith("# Runs MLflow\n\nGénéré le 20/12/2026")
    assert "2 runs." in md
    assert "## Colab" in md and "Base absente" in md
    rows = [line for line in md.splitlines() if line.startswith("| `")]
    assert len(rows) == 2
    yolo, clf = rows
    assert yolo.startswith(
        "| `bbbbbbbb` | yolo\\|v8n | phase1-classifieur | 2025-12-18 19:33 | — |"
    )
    assert "`yolo.imgsz`=640" in yolo and "`test/mAP50` 0.8123" in yolo
    assert "test/recall/leaf" not in yolo
    assert "| 1 h 02 | finished |" in clf
    assert "`best_val/sante/f1_macro` 0.9731" in clf
    assert "`test_xdomain/all/sante/recall_anormal` nan" in clf
    assert "optim.lr_head" not in clf and "`val/sante/f1_macro`" not in clf


def test_report_unreadable_and_empty(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database")
    empty = _store(tmp_path / "empty.db", [])
    md = runs_report.report({"PC": bad, "Colab": empty}, today="x")
    assert "Base illisible" in md and "Aucun run." in md


def test_store_opened_read_only(tmp_path):
    db = _store(tmp_path / "mlflow.db", [CLF])
    before = db.read_bytes()
    runs_report.read_runs(db)
    assert db.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mlflow.db"]


def test_cli(tmp_path):
    db = _store(tmp_path / "mlflow.db", [CLF])
    out = tmp_path / "reports" / "runs.md"
    runs_report.main(["--store", f"Essai={db}", "--out", str(out)])
    md = out.read_text(encoding="utf-8")
    assert "## Essai" in md and "`aaaaaaaa`" in md
    with pytest.raises(SystemExit):
        runs_report.main(["--store", "sans-chemin"])


def test_real_mlflow_store(tmp_path, monkeypatch):
    """Store written by MLflow itself (local SQLite, no server): same reading."""
    mlflow = pytest.importorskip("mlflow")
    monkeypatch.setenv("MLFLOW_DISABLE_AGENT_HINT", "1")
    db = tmp_path / "mlruns" / "colab" / "mlflow.db"
    db.parent.mkdir(parents=True)
    mlflow.set_tracking_uri(f"sqlite:///{db}")
    try:
        exp = mlflow.create_experiment("phase2-detection", artifact_location=tmp_path.as_uri())
        with mlflow.start_run(experiment_id=exp, run_name="yolo-v8n") as run:
            mlflow.log_params({"model": "yolov8n.pt", "yolo.epochs": 100, "seed": 42})
            mlflow.log_metric("test/mAP50", 0.5, step=0)
            mlflow.log_metric("test/mAP50", 0.75, step=1)  # latest value kept
        with mlflow.start_run(experiment_id=exp, run_name="jeté") as gone:
            pass
        mlflow.delete_run(gone.info.run_id)
    finally:
        mlflow.set_tracking_uri(None)
    runs = runs_report.read_runs(db)
    assert [(r.run_id, r.name, r.experiment) for r in runs] == [
        (run.info.run_id, "yolo-v8n", "phase2-detection")
    ]
    assert runs[0].metrics["test/mAP50"] == 0.75
    assert ("yolo.epochs", "100") in runs_report.key_params(runs[0].params)
    md = runs_report.report({"Colab": db}, today="x")
    assert "| finished |" in md and "`test/mAP50` 0.75" in md
