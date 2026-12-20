#!/usr/bin/env bash
# Datasets in data/, archived on Google Drive (docs/data-drive.md).
#
#   tools/get_datasets.sh check                      status of every dataset (nothing downloaded)
#   tools/get_datasets.sh ready <ds>…                exit code 0 if all are ready
#   tools/get_datasets.sh download <ds>…             direct download (only datasets with a hook)
#   tools/get_datasets.sh pack <ds>…                 data/<root> → data_archives/<ds>.tar (+ .sha256)
#   tools/get_datasets.sh unpack <dir> <ds>…         <dir>/<ds>.tar → data/ (Colab: mounted Drive)
#   tools/get_datasets.sh push <ds>…                 pack, then rclone to $DRIVE_REMOTE
#   tools/get_datasets.sh pull <ds>…                 if missing: rclone from $DRIVE_REMOTE, unpack
#   tools/get_datasets.sh verify <dir> <ds>…         <dir>/<ds>.tar against its manifest
#   tools/get_datasets.sh manifest <dir> <ds>…       (re)writes <dir>/<ds>.tar.sha256
#
# Every archive has a manifest <ds>.tar.sha256 (sha256sum format), written by pack and
# checked by unpack: a mismatch stops before anything reaches data/. An archive without a
# manifest is extracted with a warning, or refused with REQUIRE_SHA256=1.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA_DIR="${DATA_DIR:-$ROOT/data}"                 # overridden by the tests
ARCHIVE_DIR="${ARCHIVE_DIR:-$ROOT/data_archives}"
DRIVE_REMOTE="${DRIVE_REMOTE:-gdrive:SerreIA/data}"  # rclone remote of the archives

# One marker per dataset, relative to data/: present ⇔ the dataset is ready (docs/data-drive.md).
declare -A MARKER=(
  [index]="index.parquet"
  [plantvillage]="plantvillage/segmented/Tomato___healthy"
  [ccmt]="ccmt/raw/Tomato/healthy"
  [plantdoc]="plantdoc/crops/test"
  [backgrounds]="backgrounds"
  [yolo]="yolo/data.yaml"
)
# Paths under data/ archived for the dataset, when they differ from its name (default: the
# name). Several paths are separated by spaces.
declare -A DIR=(
  [index]="index.parquet index_rejets.txt"
  [ccmt]="ccmt/raw"
)
# Paths left out of the archive (unused by the code).
declare -A EXCLUDE=(
  [plantvillage]="plantvillage/grayscale"
)

known() {
  [[ -n "${MARKER[$1]:-}" ]] || { echo "unknown dataset: $1 (known: ${!MARKER[*]})" >&2; exit 1; }
}

check() {
  local ds=$1
  if [[ -e "$DATA_DIR/${MARKER[$ds]}" ]]; then
    echo "$ds: ready (${MARKER[$ds]})"
  else
    echo "$ds: missing (${MARKER[$ds]})"
    return 1
  fi
}

# Direct download of a dataset, when one exists (idempotent: skip if the marker is there).
# Add one case per downloadable dataset; the others only come from the Drive.
download() {
  local ds=$1
  check "$ds" > /dev/null && { echo "$ds: already ready"; return 0; }
  case "$ds" in
    # Sources fetched by hand then prepared (docs/02-donnees.md): only the Drive serves them.
    *) echo "$ds: no direct download, use: $0 pull $ds" >&2; return 1 ;;
  esac
  check "$ds"
}

# Archive of a ready dataset: one uncompressed tar (images are already compressed), links
# followed (-h) so the expected tree holds without the original folders; downloaded
# archives and partial files stay out. Written as .part then renamed: a .tar is complete.
pack() {
  local ds=$1 dir=${DIR[$1]:-$1} ex
  local -a paths excludes=()
  read -ra paths <<< "$dir"
  for ex in ${EXCLUDE[$ds]:-}; do excludes+=("--exclude=$ex"); done
  check "$ds" > /dev/null || { echo "$ds: missing, nothing to archive" >&2; return 1; }
  mkdir -p "$ARCHIVE_DIR"
  echo "archiving data/{${paths[*]}} → $ARCHIVE_DIR/$ds.tar"
  # Hashed while it is written (one pass); the manifest is renamed right after the tar.
  if ! tar -chf - -C "$DATA_DIR" --exclude='*.zip' --exclude='*.part' --exclude='*.tar' \
    --exclude='*.sha256' --exclude=__MACOSX "${excludes[@]}" "${paths[@]}" |
    tee "$ARCHIVE_DIR/$ds.tar.part" | sha256sum | sed "s/ .*/  $ds.tar/" \
    > "$ARCHIVE_DIR/$ds.tar.sha256.part"; then
    echo "$ds: archiving failed, previous archive kept" >&2
    rm -f "$ARCHIVE_DIR/$ds.tar.part" "$ARCHIVE_DIR/$ds.tar.sha256.part"
    return 1
  fi
  mv "$ARCHIVE_DIR/$ds.tar.part" "$ARCHIVE_DIR/$ds.tar"
  mv "$ARCHIVE_DIR/$ds.tar.sha256.part" "$ARCHIVE_DIR/$ds.tar.sha256"
  echo "$ds: sha256 $(expected_sha "$ARCHIVE_DIR" "$ds")"
}

# SHA-256 expected for <dir>/<ds>.tar, read from its manifest; empty without manifest.
expected_sha() {
  local f="$1/$2.tar.sha256" sum=""
  if [[ -f $f ]]; then read -r sum _ < "$f" || true; fi
  echo "$sum"
}

# Manifest (re)written from the archive as it is now: archives packed before the
# manifests, or a tar checked by hand.
manifest() {
  local dir=$1 ds=$2
  [[ -f "$dir/$ds.tar" ]] || { echo "$ds: no archive $dir/$ds.tar" >&2; return 1; }
  (cd "$dir" && sha256sum "$ds.tar") > "$dir/$ds.tar.sha256.part" || return 1
  mv "$dir/$ds.tar.sha256.part" "$dir/$ds.tar.sha256"
  echo "$ds: manifest $dir/$ds.tar.sha256 written"
}

# Archive compared with its manifest, without extracting it.
verify() {
  local dir=$1 ds=$2 want got
  [[ -f "$dir/$ds.tar" ]] || { echo "$ds: no archive $dir/$ds.tar" >&2; return 1; }
  want=$(expected_sha "$dir" "$ds")
  [[ -n $want ]] || {
    echo "$ds: no manifest $dir/$ds.tar.sha256 ($0 manifest $dir $ds)" >&2
    return 1
  }
  got=$(sha256sum < "$dir/$ds.tar")
  got=${got%% *}
  if [[ $got != "$want" ]]; then
    echo "$ds: SHA-256 MISMATCH for $dir/$ds.tar: expected $want, got $got" >&2
    return 1
  fi
  echo "$ds: sha256 ok ($got)"
}

# Extraction from a folder of archives (mounted Drive on Colab): one sequential read of
# the tar, then the files are read from the local disk, never through the mount. The tar is
# hashed during that same read and extracted into a staging folder of data/, merged into
# data/ only if the SHA-256 matches the manifest: a corrupt archive leaves data/ unchanged.
unpack() {
  local src=$1 ds=$2 want got stage status=0
  if check "$ds" > /dev/null; then
    echo "$ds: already ready"
    return 0
  fi
  [[ -f "$src/$ds.tar" ]] || { echo "$ds: no archive $src/$ds.tar" >&2; return 1; }
  want=$(expected_sha "$src" "$ds")
  if [[ -z $want ]]; then
    if [[ ${REQUIRE_SHA256:-0} == 1 ]]; then
      echo "$ds: no manifest $src/$ds.tar.sha256 and REQUIRE_SHA256=1: not extracted" >&2
      return 1
    fi
    echo "$ds: WARNING no manifest $src/$ds.tar.sha256, archive not verified" \
      "($0 manifest $src $ds)" >&2
  fi
  mkdir -p "$DATA_DIR"
  stage=$(mktemp -d "$DATA_DIR/.unpack-$ds.XXXXXX")
  mkdir "$stage/tree"
  mkfifo "$stage/fifo"
  echo "extracting $src/$ds.tar"
  sha256sum < "$stage/fifo" > "$stage/sum" &
  local hasher=$!
  # tar may stop before the padding at the end: the rest is drained so that it is hashed.
  tee "$stage/fifo" < "$src/$ds.tar" |
    { tar -xf - -C "$stage/tree" && cat > /dev/null; } || status=1
  wait "$hasher" || status=1
  read -r got _ < "$stage/sum" || got=""
  if [[ $status -ne 0 ]]; then
    echo "$ds: extraction of $src/$ds.tar failed, data/ unchanged" >&2
  elif [[ -n $want && $got != "$want" ]]; then
    echo "$ds: SHA-256 MISMATCH for $src/$ds.tar: expected $want, got $got." \
      "Corrupt or replaced archive, data/ unchanged: fetch it again (pull) or, if this" \
      "archive is the right one, rewrite its manifest ($0 manifest $src $ds)" >&2
    status=1
  else
    [[ -n $want ]] && echo "$ds: sha256 ok"
    # Hard links (same file system, nothing copied), plain copy as a fallback.
    cp -al --remove-destination "$stage/tree/." "$DATA_DIR/" 2> /dev/null ||
      cp -a --remove-destination "$stage/tree/." "$DATA_DIR/" || status=1
  fi
  rm -rf "$stage"
  [[ $status -eq 0 ]] || return 1
  check "$ds"
}

need_rclone() {
  local remote=${DRIVE_REMOTE%%:*}
  command -v rclone > /dev/null || {
    echo "rclone missing: sudo apt install rclone, then rclone config create $remote drive scope=drive" >&2
    return 1
  }
  rclone listremotes | grep -qx "$remote:" || {
    echo "remote $remote missing: rclone config create $remote drive scope=drive" >&2
    return 1
  }
}

# Export of a ready dataset to Google Drive (PC); the archive stays in data_archives/.
push() {
  local ds=$1
  need_rclone || return 1
  pack "$ds" || return 1
  echo "uploading $ARCHIVE_DIR/$ds.tar{,.sha256} → $DRIVE_REMOTE"
  rclone copy "$ARCHIVE_DIR" "$DRIVE_REMOTE" --include "/$ds.tar" --include "/$ds.tar.sha256" \
    --progress
}

# Dataset missing locally: its archive and its manifest are fetched from Google Drive, then
# the archive is checked and extracted (unpack). Never replaces a dataset already present.
pull() {
  local ds=$1
  if check "$ds" > /dev/null; then
    echo "$ds: already ready"
    return 0
  fi
  need_rclone || return 1
  mkdir -p "$ARCHIVE_DIR"
  echo "fetching $DRIVE_REMOTE/$ds.tar{,.sha256} → $ARCHIVE_DIR"
  rclone copy "$DRIVE_REMOTE" "$ARCHIVE_DIR" --include "/$ds.tar" --include "/$ds.tar.sha256" \
    --progress || return 1
  unpack "$ARCHIVE_DIR" "$ds"
}

[[ $# -gt 0 ]] || { sed -n '2,17p' "$0"; exit 1; }
cmd=$1; shift
case "$cmd" in
check)
  for ds in "${!MARKER[@]}"; do check "$ds" || true; done
  ;;
ready)
  for ds in "$@"; do known "$ds"; check "$ds" || exit 1; done
  ;;
download | pack | push | pull)
  status=0
  for ds in "$@"; do known "$ds"; "$cmd" "$ds" || status=1; done
  exit $status
  ;;
unpack | verify | manifest)
  [[ $# -ge 2 ]] || { echo "usage: $0 $cmd <dir> <ds>…" >&2; exit 1; }
  src=$1; shift
  status=0
  for ds in "$@"; do known "$ds"; "$cmd" "$src" "$ds" || status=1; done
  exit $status
  ;;
*)
  echo "unknown command: $cmd" >&2; sed -n '2,17p' "$0"; exit 1
  ;;
esac
