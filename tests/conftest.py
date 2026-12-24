"""Without the `vision` extra (CI, server only: `uv sync --extra backend --extra controle`),
the test files that need it are left out instead of failing at import."""

import os
from importlib.util import find_spec

# One OpenMP/BLAS thread by default, set before LightGBM, torch or numpy are imported: on a
# loaded machine, LightGBM on every core spins and a 20 s test takes more than 20 min. Export
# OMP_NUM_THREADS (or the others) to override.
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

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
