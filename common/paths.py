"""Where relative paths of the configuration lead (docs/18 O4).

In a checkout of the repository (`make`, `edge/deploy.sh`), a relative path such as
`edge/models/current` or `data/images` is relative to its root, as it always was.

Installed from a release (`edge/install_release.sh`), the code sits in the site-packages of a
versioned venv, replaced at each version. `SERREIA_ROOT` then names the directory of the site,
which outlives the releases: models, archive, controller state, `serre.yaml` and `config.yaml`
of the greenhouse. A relative path is taken there if it exists there, else in the installed
code if it ships with it (`regles.yaml`, `recettes.yaml`…), else there again (what the services
create: archive, images, state).
"""

import os
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]  # root of the checkout, or site-packages


def site_root() -> Path | None:
    """Directory of the site (`SERREIA_ROOT`), None in a checkout of the repository."""
    root = os.environ.get("SERREIA_ROOT")
    return Path(root) if root else None


def resolve(path: Path | str) -> Path:
    path = Path(path)
    if path.is_absolute():
        return path
    site = site_root()
    if site is None:
        return CODE / path
    if (site / path).exists() or not (CODE / path).exists():
        return site / path
    return CODE / path
