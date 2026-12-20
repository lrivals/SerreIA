"""Datasets archived on Google Drive: get_datasets.sh pack/unpack, SHA-256 manifests (docs/18
V8) and drive_data.prepare_data."""

import hashlib
import os
import shutil
import subprocess

import pytest

from tools.notebooks import drive_data

SCRIPT = drive_data.GET_DATASETS

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("tar") is None, reason="bash and tar required"
)


def _sh(*args, data_dir, archive_dir=None, **env_extra):
    env = dict(os.environ, DATA_DIR=str(data_dir), **env_extra)
    if archive_dir:
        env["ARCHIVE_DIR"] = str(archive_dir)
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)


def _tar_names(path) -> list[str]:
    out = subprocess.run(["tar", "-tf", str(path)], capture_output=True, text=True, check=True)
    return out.stdout.split()


def _plantvillage(data):
    """Marker folder, a linked folder, grayscale/ (excluded) and files that must stay out."""
    (data / "raw").mkdir(parents=True)
    (data / "raw" / "img.jpg").write_bytes(b"jpg")
    pv = data / "plantvillage"
    (pv / "segmented" / "Tomato___healthy").mkdir(parents=True)
    (pv / "segmented" / "Tomato___healthy" / "a_final_masked.jpg").write_bytes(b"jpg")
    (pv / "grayscale").mkdir()
    (pv / "grayscale" / "g.jpg").write_bytes(b"jpg")
    (pv / "color").symlink_to("../raw")
    (pv / "dl.zip").write_bytes(b"zip")
    (pv / "dl.part").write_bytes(b"partial")


def test_pack_unpack_roundtrip(tmp_path):
    src, arch, dst = tmp_path / "src", tmp_path / "arch", tmp_path / "dst"
    _plantvillage(src)
    assert _sh("pack", "plantvillage", data_dir=src, archive_dir=arch).returncode == 0
    assert (arch / "plantvillage.tar").is_file()
    assert not (arch / "plantvillage.tar.part").exists()
    names = _tar_names(arch / "plantvillage.tar")
    assert "plantvillage/segmented/Tomato___healthy/a_final_masked.jpg" in names
    assert not any(n.endswith((".zip", ".part")) for n in names)
    assert not any("grayscale" in n for n in names)

    assert _sh("ready", "plantvillage", data_dir=dst).returncode == 1
    assert _sh("unpack", str(arch), "plantvillage", data_dir=dst).returncode == 0
    assert _sh("ready", "plantvillage", data_dir=dst).returncode == 0
    # Links followed when packing: real files, no more link to data/raw.
    img = dst / "plantvillage" / "color" / "img.jpg"
    assert img.is_file() and not (dst / "plantvillage" / "color").is_symlink()


def test_pack_several_paths(tmp_path):
    src, arch = tmp_path / "src", tmp_path / "arch"
    src.mkdir()
    (src / "index.parquet").write_bytes(b"pq")
    (src / "index_rejets.txt").write_text("")
    (src / "ccmt").mkdir()  # not part of the index archive
    assert _sh("pack", "index", data_dir=src, archive_dir=arch).returncode == 0
    assert sorted(_tar_names(arch / "index.tar")) == ["index.parquet", "index_rejets.txt"]


def test_pack_missing_and_unknown(tmp_path):
    assert _sh("pack", "ccmt", data_dir=tmp_path).returncode != 0
    assert _sh("ready", "nope", data_dir=tmp_path).returncode != 0


def test_prepare_data_ways(tmp_path):
    src, drive, dst = tmp_path / "src", tmp_path / "drive", tmp_path / "dst"
    _plantvillage(src)
    assert _sh("pack", "plantvillage", data_dir=src, archive_dir=drive / "data").returncode == 0
    # Mounted Drive (Colab): archive extracted, then the dataset is ready.
    way = drive_data.prepare_data(
        "plantvillage", drive_dir=drive, data_dir=dst, download=False, remote=None
    )
    assert way == "drive"
    assert drive_data.prepare_data("plantvillage", drive_dir=drive, data_dir=dst) == "ready"


def test_prepare_data_nothing(tmp_path):
    with pytest.raises(RuntimeError, match="push backgrounds"):
        drive_data.prepare_data(
            "backgrounds", drive_dir=None, data_dir=tmp_path, download=False, remote=None
        )


def test_periodic_sync_inactive_outside_colab():
    with drive_data.PeriodicSync(drive_data.OUTPUTS) as sync:
        assert not sync.active
    assert sync.srcs == drive_data.OUTPUTS


def _sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _packed(tmp_path):
    """plantvillage packed into tmp_path/arch: (archive folder, empty destination)."""
    src, arch = tmp_path / "src", tmp_path / "arch"
    _plantvillage(src)
    assert _sh("pack", "plantvillage", data_dir=src, archive_dir=arch).returncode == 0
    return arch, tmp_path / "dst"


def test_pack_writes_manifest(tmp_path):
    arch, _ = _packed(tmp_path)
    tar, manifest = arch / "plantvillage.tar", arch / "plantvillage.tar.sha256"
    # sha256sum format, name relative: `sha256sum -c` works from the archive folder.
    assert manifest.read_text() == f"{_sha256(tar)}  plantvillage.tar\n"
    assert not list(arch.glob("*.part"))
    check = subprocess.run(["sha256sum", "-c", manifest.name], cwd=arch, capture_output=True)
    assert check.returncode == 0
    assert _sh("verify", str(arch), "plantvillage", data_dir=tmp_path).returncode == 0


def test_unpack_refuses_corrupt_archive(tmp_path):
    arch, dst = _packed(tmp_path)
    tar = arch / "plantvillage.tar"
    data = bytearray(tar.read_bytes())
    # Content of a file (block-aligned, not a header): the tar stays readable.
    at = next(i for i in range(0, len(data), 512) if data[i : i + 4] == b"jpg\0")
    data[at] ^= 0xFF
    tar.write_bytes(bytes(data))

    r = _sh("unpack", str(arch), "plantvillage", data_dir=dst)
    assert r.returncode == 1
    assert "SHA-256 MISMATCH" in r.stderr and "data/ unchanged" in r.stderr
    # Nothing reaches data/: no dataset, no staging folder left behind.
    assert not (dst / "plantvillage").exists()
    assert list(dst.iterdir()) == []
    assert _sh("verify", str(arch), "plantvillage", data_dir=dst).returncode == 1

    # Archive accepted as it is: manifest rewritten, then extracted.
    assert _sh("manifest", str(arch), "plantvillage", data_dir=dst).returncode == 0
    assert _sh("verify", str(arch), "plantvillage", data_dir=dst).returncode == 0
    assert _sh("unpack", str(arch), "plantvillage", data_dir=dst).returncode == 0


def test_unpack_without_manifest(tmp_path):
    arch, dst = _packed(tmp_path)
    (arch / "plantvillage.tar.sha256").unlink()
    r = _sh("unpack", str(arch), "plantvillage", data_dir=dst, REQUIRE_SHA256="1")
    assert r.returncode == 1 and "REQUIRE_SHA256" in r.stderr
    assert not (dst / "plantvillage").exists()
    # Archive packed before the manifests: extracted with a warning.
    r = _sh("unpack", str(arch), "plantvillage", data_dir=dst)
    assert r.returncode == 0 and "WARNING no manifest" in r.stderr
    assert _sh("ready", "plantvillage", data_dir=dst).returncode == 0
    assert _sh("verify", str(arch), "plantvillage", data_dir=dst).returncode == 1


def test_unpack_merges_into_existing_folder(tmp_path):
    """ccmt archives ccmt/raw only: data/ccmt/augmented, present, is kept."""
    src, arch, dst = tmp_path / "src", tmp_path / "arch", tmp_path / "dst"
    (src / "ccmt" / "raw" / "Tomato" / "healthy").mkdir(parents=True)
    (src / "ccmt" / "raw" / "Tomato" / "healthy" / "a.jpg").write_bytes(b"jpg")
    (dst / "ccmt" / "augmented").mkdir(parents=True)
    (dst / "ccmt" / "augmented" / "b.jpg").write_bytes(b"kept")
    assert _sh("pack", "ccmt", data_dir=src, archive_dir=arch).returncode == 0
    assert _sh("unpack", str(arch), "ccmt", data_dir=dst).returncode == 0
    assert (dst / "ccmt" / "raw" / "Tomato" / "healthy" / "a.jpg").read_bytes() == b"jpg"
    assert (dst / "ccmt" / "augmented" / "b.jpg").read_bytes() == b"kept"
    assert sorted(p.name for p in dst.iterdir()) == ["ccmt"]


FAKE_RCLONE = """#!/usr/bin/env bash
# rclone stand-in: remote "fake:" is the folder $FAKE_DRIVE; copy honours --include /<name>.
case $1 in
listremotes) echo "fake:" ;;
copy)
  src=${2/fake:/$FAKE_DRIVE/} dst=${3/fake:/$FAKE_DRIVE/}; shift 3
  while [[ $# -gt 0 ]]; do
    [[ $1 == --include ]] && { [[ -f $src/${2#/} ]] && cp "$src/${2#/}" "$dst/"; shift; }
    shift
  done ;;
esac
"""


def _fake_rclone(tmp_path, drive):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "rclone").write_text(FAKE_RCLONE)
    (bin_dir / "rclone").chmod(0o755)
    path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    return {"PATH": path, "FAKE_DRIVE": str(drive), "DRIVE_REMOTE": "fake:"}


def test_push_pull_carry_the_manifest(tmp_path):
    """push sends the tar and its manifest; pull fetches both and checks before extracting."""
    src, drive, dst = tmp_path / "src", tmp_path / "drive", tmp_path / "dst"
    drive.mkdir()
    _plantvillage(src)
    env = _fake_rclone(tmp_path, drive)
    r = _sh("push", "plantvillage", data_dir=src, archive_dir=tmp_path / "arch", **env)
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in drive.iterdir()) == [
        "plantvillage.tar",
        "plantvillage.tar.sha256",
    ]

    r = _sh("pull", "plantvillage", data_dir=dst, archive_dir=tmp_path / "local", **env)
    assert r.returncode == 0, r.stderr
    assert "sha256 ok" in r.stdout
    assert _sh("ready", "plantvillage", data_dir=dst).returncode == 0

    # Archive altered on the Drive: refused after download.
    dst2 = tmp_path / "dst2"
    (drive / "plantvillage.tar").write_bytes((drive / "plantvillage.tar").read_bytes()[:-1] + b"x")
    r = _sh("pull", "plantvillage", data_dir=dst2, archive_dir=tmp_path / "local2", **env)
    assert r.returncode == 1 and "SHA-256 MISMATCH" in r.stderr
    assert not (dst2 / "plantvillage").exists()
