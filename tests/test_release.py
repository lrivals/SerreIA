"""Deployment by artefact (docs/18 O4): the release wheel really built and its contents,
`edge/install_release.sh` in a temporary prefix with fake `uv`, `systemctl`, `mosquitto_sub` and
`curl` for `/healthz` (checksums, atomic switch, health check as in edge/deploy.sh, automatic and
manual rollback), and the paths of an installed release (common.paths)."""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml

from common import paths

REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / "edge" / "install_release.sh"
ARTEFACTS = REPO / "tools" / "artefacts.sh"
TOOLS = ("bash", "tar", "sha256sum", "curl")
needs_tools = pytest.mark.skipif(not all(map(shutil.which, TOOLS)), reason=", ".join(TOOLS))

# Read at run time from the installed code (docs/18 O4): must be in the wheel.
DATA = [
    "edge/config.yaml",
    "edge/controller/serre.yaml",
    "edge/controller/regles.yaml",
    "edge/controller/recettes.yaml",
    "edge/controller/pathogenes.yaml",
    "edge/install_release.sh",
    "edge/systemd/release/serreia-controller.conf",
    "edge/systemd/release/serreia-api.conf",
    "edge/systemd/serreia-api.service",
    "backend/agent/regles.yaml",
    "backend/db/migrations/env.py",
    "backend/db/migrations/script.py.mako",
    "sim/scenarios/journee.yaml",
    "sim/scenarios/journee.attendus.yaml",
    "vision/datasets/taxonomy.yaml",
    "hardware/mesures.toml",
    "common/paths.py",
]


# --- common.paths --------------------------------------------------------------------------


def test_paths_of_a_checkout_are_relative_to_the_repository(monkeypatch):
    monkeypatch.delenv("SERREIA_ROOT", raising=False)
    assert paths.resolve("edge/models/current") == paths.CODE / "edge/models/current"
    assert paths.resolve("/abs/x") == Path("/abs/x")


def test_paths_of_a_release_prefer_the_site_then_the_code(monkeypatch, tmp_path):
    monkeypatch.setenv("SERREIA_ROOT", str(tmp_path))
    regles = "edge/controller/regles.yaml"
    assert paths.resolve(regles) == paths.CODE / regles  # shipped with the code
    assert paths.resolve("edge/archive") == tmp_path / "edge/archive"  # created by the services
    (tmp_path / regles).parent.mkdir(parents=True)
    (tmp_path / regles).write_text("{}")
    assert paths.resolve(regles) == tmp_path / regles  # the site overrides the default


# --- artefacts (tools/artefacts.sh, make artefacts, release.yml) --------------------------


@pytest.fixture(scope="module")
def artefacts(tmp_path_factory):
    """The real artefacts of the current version, built once (a few seconds)."""
    tmp = tmp_path_factory.mktemp("artefacts")
    (tmp / "front/dist/assets").mkdir(parents=True)
    (tmp / "front/dist/index.html").write_text("<!doctype html>")
    (tmp / "front/dist/assets/app.js").write_text("console.log(1)")
    env = dict(os.environ, FRONT_DIST=str(tmp / "front/dist"), PYTHON=sys.executable)
    env.pop("TAG", None)
    r = subprocess.run(["bash", ARTEFACTS, tmp / "dist"], env=env, capture_output=True,
                       text=True, timeout=300)  # fmt: skip
    if r.returncode and "hatchling" in r.stdout + r.stderr:
        pytest.skip(f"hatchling introuvable (hors ligne ?) : {r.stderr[-300:]}")
    assert r.returncode == 0, r.stderr
    return tmp / "dist"


def version() -> str:
    import tomllib

    return tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]


@needs_tools
def test_wheel_carries_the_data_read_at_run_time(artefacts):
    wheel = artefacts / f"serreia-{version()}-py3-none-any.whl"
    names = zipfile.ZipFile(wheel).namelist()
    assert not [n for n in DATA if n not in names]
    assert any(n.startswith("backend/db/migrations/versions/") for n in names)
    for pkg in ("common", "vision", "edge", "backend", "sim", "tools", "hardware"):
        assert f"{pkg}/__init__.py" in names
    secret = (".env", ".onnx", ".hef", ".pt", "secrets.h", "/passwd")
    forbidden = [n for n in names if n.endswith(secret) or n.startswith(("edge/models/", "data/"))]
    assert forbidden == []
    assert not any(n.startswith(("tests/", "frontend/", "notebooks/")) for n in names)


@needs_tools
def test_front_tarball_and_checksums(artefacts):
    v = version()
    with tarfile.open(artefacts / f"serreia-front-{v}.tar.gz") as t:
        members = t.getnames()
    assert "dist/index.html" in members and all(m.split("/")[0] == "dist" for m in members)
    lines = (artefacts / "SHA256SUMS").read_text().splitlines()
    sums = dict(reversed(line.split()) for line in lines)
    assert set(sums) == {f"serreia-{v}-py3-none-any.whl", f"serreia-front-{v}.tar.gz"}
    for name, digest in sums.items():
        assert hashlib.sha256((artefacts / name).read_bytes()).hexdigest() == digest


@needs_tools
def test_tag_must_match_the_version(tmp_path):
    env = dict(os.environ, TAG="v99.0.0", PYTHON=sys.executable)
    r = subprocess.run(["bash", ARTEFACTS, tmp_path / "dist"], env=env, capture_output=True,
                       text=True, timeout=60)  # fmt: skip
    assert r.returncode == 1 and "v99.0.0" in r.stderr
    assert not (tmp_path / "dist").exists() or not any((tmp_path / "dist").iterdir())


def test_release_workflow_writes_only_in_the_publish_job():
    wf = yaml.safe_load((REPO / ".github/workflows/release.yml").read_text())
    on = wf.get("on", wf.get(True))  # `on` is a boolean for YAML 1.1
    assert on["push"]["tags"] == ["v*"] and "workflow_dispatch" in on
    assert wf["permissions"] == {"contents": "read"}
    assert "permissions" not in wf["jobs"]["build"]
    publish = wf["jobs"]["publish"]
    assert publish["permissions"] == {"contents": "write"}
    assert publish["if"] == "github.ref_type == 'tag'"  # workflow_dispatch: build only


# --- edge/install_release.sh -------------------------------------------------------------

# `uv venv` makes a fake venv; `uv pip install` copies the file `etat` of the wheel next to it
# (a version "works" when it says so), and fails on `etat` = casse.
FAKE_UV = r"""#!/usr/bin/env python3
import os, sys, zipfile
from pathlib import Path
open(os.environ["JOURNAL"], "a").write("uv " + " ".join(sys.argv[1:]) + "\n")
if sys.argv[1] == "venv":
    (Path(sys.argv[-1]) / "bin").mkdir(parents=True)
    (Path(sys.argv[-1]) / "bin/python").write_text("#!/bin/sh\n")
else:
    venv = Path(sys.argv[sys.argv.index("--python") + 1]).parents[1]
    z = zipfile.ZipFile(sys.argv[-1].split("file://", 1)[1])
    etat = z.read("etat").decode() if "etat" in z.namelist() else "ok"
    (venv / "etat").write_text(etat)
    sys.exit(etat == "casse")
"""
ETAT = '"$(cat "$SERREIA_PREFIX/current/etat")"'
FAKES = {
    "sudo": 'exec "$@"',
    "systemctl": f'echo "systemctl $*" >>"$JOURNAL"\n[ "$1" != is-active ] || [ {ETAT} != plante ]',
    "mosquitto_sub": 'echo "mosquitto_sub $*" >>"$JOURNAL"\n'
    f"[ {ETAT} = muet ] && echo offline || echo online",
}
# `curl` on /healthz answers from `etat` (api_ko: in error); downloads go to the real curl.
FAKE_CURL = f"""case "$*" in
  *healthz*) echo "curl $*" >>"$JOURNAL"; [ {ETAT} != api_ko ] ;;
  *) exec "$REAL_CURL" "$@" ;;
esac"""
AVEC_API = "serreia-controller serreia-camera serreia-vision-alerts serreia-api"


def fake_release(out: Path, v: str, etat: str = "ok", front: dict | None = None) -> Path:
    """Artefacts of version `v` in `out`: a wheel with `etat` and the defaults of the site."""
    out.mkdir(parents=True, exist_ok=True)
    wheel, tgz = out / f"serreia-{v}-py3-none-any.whl", out / f"serreia-front-{v}.tar.gz"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("etat", etat)
        z.writestr("edge/config.yaml", f"# config {v}\n")
        z.writestr("edge/controller/serre.yaml", f"# serre {v}\n")
    with tarfile.open(tgz, "w:gz") as t:
        for name, text in (front or {"dist/index.html": v}).items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    sums = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in (wheel, tgz)]
    (out / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    return out


class Pi:
    def __init__(self, tmp: Path):
        self.prefix, self.bin, self.journal = tmp / "opt", tmp / "bin", tmp / "journal"
        self.rel = tmp / "rel"
        self.bin.mkdir()
        (self.bin / "uv").write_text(FAKE_UV)
        for name, body in {**FAKES, "curl": FAKE_CURL}.items():
            (self.bin / name).write_text(f"#!/bin/sh\n{body}\n")
        for f in self.bin.iterdir():
            f.chmod(0o755)

    def release(self, v: str, **kw) -> Path:
        return fake_release(self.rel / f"v{v}", v, **kw)

    def run(self, *args, **env) -> subprocess.CompletedProcess:
        self.journal.write_text("")
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", JOURNAL=str(self.journal),
                   REAL_CURL=shutil.which("curl") or "curl", SERREIA_PREFIX=str(self.prefix), SERREIA_RELEASES_URL=f"file://{self.rel}",
                   ATTENTE_S="1", STABLE_S="0", **env)  # fmt: skip
        env.pop("SERREIA_ROOT", None)
        return subprocess.run(["bash", INSTALL, *map(str, args)], env=env, capture_output=True,
                              text=True, timeout=60)  # fmt: skip

    def link(self, name: str) -> str | None:
        p = self.prefix / name
        return Path(os.readlink(p)).name if p.is_symlink() else None

    @property
    def releases(self) -> set[str]:
        return {p.name for p in (self.prefix / "releases").iterdir()}


@pytest.fixture
def pi(tmp_path):
    return Pi(tmp_path)


@needs_tools
def test_installs_switches_and_rolls_back(pi):
    pi.release("1.0.0")
    r = pi.run("v1.0.0")  # downloaded (file:// stands for the GitHub release)
    assert r.returncode == 0, r.stderr
    assert pi.link("current") == "1.0.0" and pi.link("precedent") is None
    log = pi.journal.read_text()
    assert "--system-site-packages" in log and "serreia[edge,controle] @ file://" in log
    assert "systemctl restart serreia-controller serreia-camera serreia-vision-alerts" in log
    rel = pi.prefix / "releases/1.0.0"
    assert (rel / "frontend/dist/index.html").read_text() == "1.0.0"
    assert (rel / "SHA256SUMS").is_file()
    site = pi.prefix / "site"
    assert (site / "edge/controller/serre.yaml").read_text() == "# serre 1.0.0\n"
    assert (site / "edge/models").is_dir()
    (site / "edge/controller/serre.yaml").write_text("# serre de la serre\n")

    r = pi.run("1.1.0", "--depuis", pi.release("1.1.0"))  # local files
    assert r.returncode == 0, r.stderr
    assert pi.link("current") == "1.1.0" and pi.link("precedent") == "1.0.0"
    assert (site / "edge/controller/serre.yaml").read_text() == "# serre de la serre\n"  # kept

    assert pi.run("--rollback").returncode == 0
    assert pi.link("current") == "1.0.0" and pi.link("precedent") == "1.1.0"
    assert "systemctl restart" in pi.journal.read_text()
    assert pi.run("--rollback").returncode == 0 and pi.link("current") == "1.1.0"  # and back
    assert "en service : 1.1.0" in pi.run("--etat").stdout
    r = pi.run("1.1.0", "--depuis", pi.rel / "v1.1.0")
    assert r.returncode == 1 and "déjà en service" in r.stderr


@needs_tools
@pytest.mark.parametrize("defaut", ["somme", "ligne", "front"])
def test_wrong_artefacts_are_refused_before_anything_changes(pi, defaut):
    assert pi.run("1.0.0", "--depuis", pi.release("1.0.0")).returncode == 0
    front = {"dist/index.html": "x", "../../evil": "x"} if defaut == "front" else None
    rel = pi.release("2.0.0", front=front)
    if defaut == "somme":
        with zipfile.ZipFile(rel / "serreia-2.0.0-py3-none-any.whl", "a") as z:
            z.writestr("intrus.py", "")
    if defaut == "ligne":  # the wheel is no longer covered by SHA256SUMS
        lines = (rel / "SHA256SUMS").read_text().splitlines()
        (rel / "SHA256SUMS").write_text(lines[1] + "\n")
    r = pi.run("2.0.0", "--depuis", rel)
    assert r.returncode == 1 and "release refusée" in r.stderr, r.stderr
    assert pi.journal.read_text() == ""  # neither uv nor systemctl
    assert pi.link("current") == "1.0.0" and pi.releases == {"1.0.0"}
    assert not list(pi.prefix.glob(".telechargement*"))


@needs_tools
@pytest.mark.parametrize("etat", ["plante", "muet"])
def test_failed_version_is_rolled_back(pi, etat):
    assert pi.run("1.0.0", "--depuis", pi.release("1.0.0")).returncode == 0
    r = pi.run("2.0.0", "--depuis", pi.release("2.0.0", etat=etat))
    assert r.returncode == 1 and "1.0.0 en service" in r.stderr, r.stderr
    assert pi.link("current") == "1.0.0" and pi.link("precedent") is None
    assert pi.journal.read_text().count("systemctl restart") == 2


@needs_tools
def test_failed_first_version_can_be_installed_again(pi):
    r = pi.run("1.0.0", "--depuis", pi.release("1.0.0", etat="muet"))
    assert r.returncode == 1 and "corriger puis relancer" in r.stderr
    assert "exporter SERREIA_MQTT_USER" in r.stderr  # anonymous check: the likely cause
    assert pi.link("current") is None
    r = pi.run("1.0.0", "--depuis", pi.release("1.0.0"))
    assert r.returncode == 0, r.stderr
    assert pi.link("current") == "1.0.0"


@needs_tools
def test_failed_install_changes_nothing(pi):
    assert pi.run("1.0.0", "--depuis", pi.release("1.0.0")).returncode == 0
    r = pi.run("2.0.0", "--depuis", pi.release("2.0.0", etat="casse"))
    assert r.returncode == 1 and "rien n'a changé" in r.stderr
    assert pi.link("current") == "1.0.0" and pi.releases == {"1.0.0"}
    assert "systemctl" not in pi.journal.read_text()


@needs_tools
def test_refusals_without_effect(pi):
    assert pi.run("--rollback").returncode == 1  # nothing installed yet
    r = pi.run("../../etc")
    assert r.returncode == 1 and "version invalide" in r.stderr
    r = pi.run("3.0.0")  # not published
    assert r.returncode == 1 and "téléchargement impossible" in r.stderr
    assert pi.journal.read_text() == "" and pi.link("current") is None


@needs_tools
def test_old_releases_are_pruned(pi):
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"):
        assert pi.run(v, "--depuis", pi.release(v)).returncode == 0
    assert pi.releases == {"1.2.0", "1.3.0", "1.4.0"}
    assert pi.link("current") == "1.4.0" and pi.link("precedent") == "1.3.0"


@needs_tools
def test_api_deployed_is_checked_on_healthz(pi):
    assert pi.run("1.0.0", "--depuis", pi.release("1.0.0")).returncode == 0
    log = pi.journal.read_text()  # the three services of the Pi: no API, no /healthz
    assert "curl" not in log and "mosquitto_sub" in log
    r = pi.run("1.1.0", "--depuis", pi.release("1.1.0"), SERREIA_DEPLOY_SERVICES=AVEC_API,
               SERREIA_HEALTHZ_URL="http://serveur:8000/healthz")  # fmt: skip
    assert r.returncode == 0, r.stderr
    log = pi.journal.read_text()
    assert f"systemctl restart {AVEC_API}" in log
    assert "systemctl is-active --quiet serreia-api" in log
    assert "curl " in log and "http://serveur:8000/healthz" in log


@needs_tools
def test_api_failing_healthz_is_rolled_back(pi):
    assert pi.run("1.0.0", "--depuis", pi.release("1.0.0")).returncode == 0
    # Active for systemd, online on MQTT, /healthz in error.
    rel = pi.release("2.0.0", etat="api_ko")
    r = pi.run("2.0.0", "--depuis", rel, SERREIA_DEPLOY_SERVICES=AVEC_API, HEALTHZ_ESSAIS="3",
               HEALTHZ_DELAI_S="0")  # fmt: skip
    assert r.returncode == 1 and "1.0.0 en service" in r.stderr, r.stderr
    assert "/healthz après 3 essais" in r.stderr
    assert pi.link("current") == "1.0.0" and pi.link("precedent") is None
    log = pi.journal.read_text()
    assert log.count("http://127.0.0.1:8000/healthz") == 3 + 1  # 3 failed, 1 after the rollback


@needs_tools
def test_api_alone_needs_neither_controller_nor_mqtt(pi):
    # A server: the controller would be offline, but it is not deployed there.
    rel = pi.release("1.0.0", etat="muet")
    r = pi.run("1.0.0", "--depuis", rel, SERREIA_DEPLOY_SERVICES="serreia-api",
               SERREIA_EXTRAS="backend,controle")  # fmt: skip
    assert r.returncode == 0, r.stderr
    log = pi.journal.read_text()
    assert "mosquitto_sub" not in log and "curl " in log
    assert "serreia[backend,controle] @ file://" in log
    assert "systemctl restart serreia-api\n" in log


@needs_tools
def test_real_artefacts_install(pi, artefacts):
    v = version()
    r = pi.run(f"v{v}", "--depuis", artefacts)
    assert r.returncode == 0, r.stderr
    assert (pi.prefix / f"releases/{v}/frontend/dist/index.html").is_file()
    site = pi.prefix / "site"
    shipped = (REPO / "edge/controller/serre.yaml").read_text()
    assert (site / "edge/controller/serre.yaml").read_text() == shipped
    assert (site / "edge/config.yaml").read_text() == (REPO / "edge/config.yaml").read_text()
