"""Without the `vision` extra (CI, server only: `uv sync --extra backend --extra controle`),
the test files that need it are left out instead of failing at import."""

from importlib.util import find_spec

NEEDS_VISION = [
    "test_active_learning.py",
    "test_camera_service.py",
    "test_classifier.py",
    "test_construire_atlas.py",
    "test_dataset_stats.py",
    "test_decouper_sprites.py",
    "test_detection.py",
    "test_edge_export.py",
    "test_edge_vision.py",
    "test_growth.py",
    "test_index.py",
    "test_serre_loop.py",
    "test_taxonomy.py",
    "test_val_xdomain.py",
]

collect_ignore = [] if find_spec("torch") and find_spec("albumentations") else NEEDS_VISION
