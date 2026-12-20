#!/usr/bin/env bash
# Artefacts d'une version (docs/18 O4), les mêmes en local (`make artefacts`) et en CI
# (.github/workflows/release.yml) : dans <sortie> (dist/ par défaut),
#   serreia-<version>-py3-none-any.whl   code et données lues à l'exécution (pyproject.toml)
#   serreia-front-<version>.tar.gz       le front construit, sous dist/
#   SHA256SUMS                           sommes des deux, vérifiées par edge/install_release.sh
# Version : celle de pyproject.toml ; TAG=vX.Y.Z (la CI sur un tag) doit lui correspondre.
# Le front doit être construit avant (`npm run build`) ; FRONT_DIST=<dossier dist> le remplace.
set -euo pipefail

die() { echo "artefacts : $*" >&2; exit 1; }

cd "$(dirname "$0")/.."
OUT=$(realpath -m "${1:-dist}")
FRONT_DIST=$(realpath -m "${FRONT_DIST:-frontend/dist}")
read -r -a PYTHON <<<"${PYTHON:-python3}"  # `uv run python` aussi (make PY=…)

VERSION=$("${PYTHON[@]}" -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
if [[ -n ${TAG:-} && $TAG != "v$VERSION" ]]; then
    die "tag $TAG, mais pyproject.toml est en $VERSION : changer la version puis retaguer"
fi
[[ -f $FRONT_DIST/index.html ]] || die "front non construit ($FRONT_DIST/index.html) : cd frontend && npm run build"
[[ $(basename "$FRONT_DIST") == dist ]] || die "FRONT_DIST doit être un dossier nommé dist"

WHEEL=serreia-$VERSION-py3-none-any.whl
FRONT=serreia-front-$VERSION.tar.gz
mkdir -p "$OUT"
rm -f "$OUT"/serreia-*.whl "$OUT"/serreia-front-*.tar.gz "$OUT/SHA256SUMS"
if command -v uv >/dev/null; then
    uv build --wheel --quiet --out-dir "$OUT"
else
    "${PYTHON[@]}" -m pip wheel --no-deps --quiet --wheel-dir "$OUT" .
fi
[[ -f $OUT/$WHEEL ]] || die "wheel attendue $WHEEL absente de $OUT"
tar --create --gzip --file "$OUT/$FRONT" --sort=name --owner=0 --group=0 --numeric-owner \
    -C "$(dirname "$FRONT_DIST")" dist
(cd "$OUT" && sha256sum "$WHEEL" "$FRONT" >SHA256SUMS)
echo "version $VERSION dans $OUT :"
ls -l "$OUT"
