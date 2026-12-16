"""edge/deploy.sh (docs/18 O2) on a throwaway repository, with fake `systemctl`, `uv` and
`mosquitto_sub`: tag deployment, regression gate, automatic and manual rollback."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "edge" / "deploy.sh"
pytestmark = pytest.mark.skipif(
    not all(map(shutil.which, ("bash", "git", "rsync"))), reason="bash, git, rsync"
)

# A version of the code "works" when its file `etat` says so.
FAKES = {
    "sudo": 'exec "$@"',
    "uv": 'echo "uv $*" >>"$JOURNAL"',
    "systemctl": """echo "systemctl $*" >>"$JOURNAL"
[ "$1" != is-active ] || [ "$(cat etat)" != plante ]""",
    "mosquitto_sub": '[ "$(cat etat)" = muet ] && echo offline || echo online',
}


class Pi:
    def __init__(self, tmp: Path):
        self.origin, self.dir, self.bin = tmp / "origin", tmp / "pi", tmp / "bin"
        self.journal = tmp / "journal"
        self.bin.mkdir()
        for name, body in FAKES.items():
            (self.bin / name).write_text(f"#!/bin/sh\n{body}\n")
            (self.bin / name).chmod(0o755)
        (self.origin / "edge").mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        (self.origin / ".gitignore").write_text("edge/models/\nedge/.deploy/\n")
        shutil.copy(SCRIPT, self.origin / "edge" / "deploy.sh")
        self.release("v0.9", "ok")
        subprocess.run(["git", "clone", "-q", self.origin, self.dir], check=True)

    def git(self, *args, cwd=None) -> str:
        ident = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", *ident, *args], cwd=cwd or self.origin, check=True,
                              capture_output=True, text=True).stdout.strip()  # fmt: skip

    def release(self, tag: str, etat: str) -> None:
        (self.origin / "etat").write_text(etat)
        (self.origin / "version").write_text(tag)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", tag)
        self.git("tag", tag)

    def model(self, name: str, **porte) -> Path:
        path = self.dir.parent / "bundles" / name
        path.mkdir(parents=True)
        (path / "manifest.json").write_text("{}")
        if porte:
            (path / "porte.json").write_text(json.dumps(porte))
        return path

    def deploy(self, *args) -> subprocess.CompletedProcess:
        self.journal.write_text("")
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", JOURNAL=str(self.journal),
                   ATTENTE_S="1", STABLE_S="0")  # fmt: skip
        return subprocess.run(["bash", "edge/deploy.sh", *map(str, args)], cwd=self.dir, env=env,
                              capture_output=True, text=True, timeout=60)  # fmt: skip

    @property
    def version(self) -> str:
        return (self.dir / "version").read_text()

    @property
    def current(self) -> str | None:
        link = self.dir / "edge/models/current"
        return os.readlink(link) if link.is_symlink() else None


@pytest.fixture
def pi(tmp_path):
    return Pi(tmp_path)


def test_deploys_the_latest_tag_and_restarts_the_controller(pi):
    pi.release("v0.10", "ok")  # after v0.9 in version order, not in alphabetical order
    r = pi.deploy()
    assert r.returncode == 0, r.stderr
    assert pi.version == "v0.10"
    log = pi.journal.read_text()
    assert "systemctl restart serreia-controller" in log
    assert "--extra edge --extra controle" in log  # `uv sync` removes what is not listed


@pytest.mark.parametrize("etat", ["plante", "muet"])
def test_failed_version_is_rolled_back(pi, etat):
    pi.release("v1.0", etat)
    r = pi.deploy()
    assert r.returncode == 1 and "version précédente en service" in r.stderr
    assert pi.version == "v0.9"


def test_manual_rollback(pi):
    assert pi.deploy("--rollback").returncode == 1  # nothing noted yet
    pi.release("v1.0", "ok")
    assert pi.deploy().returncode == 0 and pi.version == "v1.0"
    r = pi.deploy("--rollback")
    assert r.returncode == 0, r.stderr
    assert pi.version == "v0.9"
    assert pi.deploy("--rollback").returncode == 0 and pi.version == "v1.0"  # and back


def test_unknown_tag_changes_nothing(pi):
    r = pi.deploy("--tag", "v7")
    assert r.returncode == 1 and "tag inconnu" in r.stderr and pi.journal.read_text() == ""


def test_model_goes_through_the_regression_gate(pi):
    assert pi.deploy(pi.model("clf-v1")).returncode == 0  # first model: nothing to compare
    assert pi.current == "clf-v1"
    good = dict(ok=True, reference="clf-v1", max_drop=0.0, splits=["gel"])
    refused = {
        "clf-v2": {},
        "clf-v3": dict(good, candidat="clf-v3", ok=False),
        "clf-v4": dict(good, candidat="clf-v3"),
        "clf-v5": dict(good, candidat="clf-v5", reference="clf-v0"),
        "clf-v6": dict(good, candidat="clf-v6", max_drop=2.0),
    }
    for name, porte in refused.items():
        r = pi.deploy(pi.model(name, **porte))
        assert r.returncode == 1 and "porte" in r.stderr, name
        assert pi.current == "clf-v1" and pi.journal.read_text() == ""
    assert pi.deploy("--sans-porte", pi.dir.parent / "bundles/clf-v2").returncode == 0
    r = pi.deploy(pi.model("clf-v7", **dict(good, candidat="clf-v7", reference="clf-v2")))
    assert r.returncode == 0, r.stderr
    assert pi.current == "clf-v7"
    pi.release("v1.0", "plante")  # the previous model comes back with the previous code
    r = pi.deploy(pi.model("clf-v8", **dict(good, candidat="clf-v8", reference="clf-v7")))
    assert r.returncode == 1 and pi.current == "clf-v7" and pi.version == "v0.9"
