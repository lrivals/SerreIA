#!/usr/bin/env bash
# Installation d'une release sur le Pi (docs/18 O4, docs/05 §6) : la wheel `serreia` et le front
# construits par la CI (.github/workflows/release.yml), sommes SHA-256 vérifiées, venv versionné,
# bascule atomique, redémarrage des services, contrôle de santé, et retour automatique à
# la version précédente en échec. Remplace le `git checkout` + `uv sync` de edge/deploy.sh.
#
#   edge/install_release.sh v0.2.0                 # téléchargée depuis la release GitHub
#   edge/install_release.sh v0.2.0 --depuis dist/  # fichiers locaux (make artefacts, scp)
#   edge/install_release.sh --rollback             # revenir à la version d'avant
#   edge/install_release.sh --etat                 # versions en service et précédente
#
# Arborescence ($SERREIA_PREFIX, /opt/serreia par défaut) :
#   releases/<version>/  venv (bin/python, paquets), frontend/dist, SHA256SUMS
#   current, precedent   liens vers releases/<version>, remplacés de façon atomique
#   site/                $SERREIA_ROOT, ce qui survit aux versions (common/paths.py) :
#                        edge/config.yaml, edge/controller/serre.yaml, edge/models, data/…
# Les unités systemd lisent current/ et site/ par les surcharges de edge/systemd/release/.
# Les bundles de modèle restent déployés par edge/deploy.sh (mode git) : voir docs/05 §6.
#
# Contrôle de santé, le même que edge/deploy.sh (docs/18 A5) : services actifs et stables,
# contrôleur `online` sur MQTT s'il est déployé, `GET /healthz` de l'API (curl) si elle l'est.
# Variables : SERREIA_DEPLOY_SERVICES (unités séparées par des espaces, les trois du Pi par
# défaut ; serveur : « serreia-api » avec SERREIA_EXTRAS=backend,controle), SERREIA_HEALTHZ_URL
# (http://127.0.0.1:8000/healthz), HEALTHZ_ESSAIS (10) et HEALTHZ_DELAI_S (3).
set -euo pipefail

read -ra SERVICES <<<"${SERREIA_DEPLOY_SERVICES:-serreia-controller serreia-camera serreia-vision-alerts}"
CONTROLEUR=serreia-controller
API=serreia-api
HEALTHZ_URL=${SERREIA_HEALTHZ_URL:-http://127.0.0.1:8000/healthz}
HEALTHZ_ESSAIS=${HEALTHZ_ESSAIS:-10}
HEALTHZ_DELAI_S=${HEALTHZ_DELAI_S:-3}
STATUS_TOPIC=serre/pi-controller/status
MQTT_AUTH=(${SERREIA_MQTT_USER:+-u "$SERREIA_MQTT_USER" -P "${SERREIA_MQTT_PASSWORD:-}"})
PREFIX=${SERREIA_PREFIX:-/opt/serreia}
SITE=${SERREIA_ROOT:-$PREFIX/site}
URL=${SERREIA_RELEASES_URL:-https://github.com/lrivals/SerreIA/releases/download}
EXTRAS=${SERREIA_EXTRAS:-edge,controle}   # serveur : backend,controle
PYTHON=${SERREIA_PYTHON:-/usr/bin/python3} # celui d'apt : picamera2 et hailo_platform
GARDER=${SERREIA_GARDER:-3}               # releases gardées sur disque, en service comprise
UV=${SERREIA_UV:-uv}  # pas `UV` : `uv run` l'exporte avec son propre chemin
ATTENTE_S=${ATTENTE_S:-90}
STABLE_S=${STABLE_S:-10}
SITE_DEFAUTS=(edge/config.yaml edge/controller/serre.yaml)  # copiés s'ils manquent au site

die() { echo "install_release : $*" >&2; exit 1; }

version_de() {  # <lien> : version vers laquelle il pointe, vide sinon
    if [[ -L $PREFIX/$1 ]]; then basename "$(readlink "$PREFIX/$1")"; fi
}

basculer() {  # <lien> <version> : remplacement atomique
    ln -sfn "releases/$2" "$PREFIX/.$1.tmp"
    mv -T "$PREFIX/.$1.tmp" "$PREFIX/$1"
}

obtenir() {  # <version> <dossier> <depuis> : les trois fichiers, copiés ou téléchargés
    local f
    for f in SHA256SUMS "$WHEEL" "$FRONT"; do
        if [[ -n $3 ]]; then
            cp "$3/$f" "$2/" || die "$f absent de $3"
        else
            curl -fsSL --retry 3 -o "$2/$f" "$URL/v$1/$f" || die "téléchargement impossible : $URL/v$1/$f"
        fi
    done
}

verifier() {  # <dossier> : chaque fichier a sa somme, et toutes sont justes
    local f
    for f in "$WHEEL" "$FRONT"; do
        awk -v f="$f" '$2 == f || $2 == "*" f { ok = 1 } END { exit !ok }' "$1/SHA256SUMS" \
            || die "$f absent de SHA256SUMS : release refusée"
    done
    (cd "$1" && sha256sum --check --strict --quiet SHA256SUMS) \
        || die "sommes SHA-256 fausses : release refusée"
    # Le front ne doit rien écrire hors de frontend/dist.
    local membres
    membres=$(tar -tzf "$1/$FRONT") || die "$FRONT illisible : release refusée"
    if grep -qvE '^dist(/|$)' <<<"$membres" || grep -qE '(^|/)\.\.(/|$)' <<<"$membres"; then
        die "$FRONT contient autre chose que dist/ : release refusée"
    fi
}

installer() {  # <version> <dossier> : venv de releases/<version>, créé à sa place définitive
    local dest=$PREFIX/releases/$1
    rm -rf "$dest"
    "$UV" venv --quiet --system-site-packages --python "$PYTHON" "$dest" \
        && "$UV" pip install --quiet --python "$dest/bin/python" "serreia[$EXTRAS] @ file://$2/$WHEEL" \
        && mkdir "$dest/frontend" && tar -xzf "$2/$FRONT" -C "$dest/frontend" \
        && cp "$2/SHA256SUMS" "$dest/"
}

completer_site() {  # <wheel> : fichiers de la serre absents du site, pris dans la release
    mkdir -p "$SITE/edge/models" "$SITE/data"
    python3 - "$1" "$SITE" "${SITE_DEFAUTS[@]}" <<'PY'
import sys
import zipfile
from pathlib import Path

wheel, site, names = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
with zipfile.ZipFile(wheel) as z:
    for name in names:
        dest = site / name
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(name))
            print(f"{dest} : exemple de la release, à adapter à la serre", file=sys.stderr)
PY
}

tous_actifs() {
    local s
    for s in "${SERVICES[@]}"; do systemctl is-active --quiet "$s" || return 1; done
}

deploye() {  # <unité> : fait partie des services déployés
    local s
    for s in "${SERVICES[@]}"; do [[ $s == "$1" ]] && return 0; done
    return 1
}

api_saine() {  # GET /healthz répond 2xx (base joignable), en quelques essais
    local i
    for ((i = 1; i <= HEALTHZ_ESSAIS; i++)); do
        if curl -fsS --max-time 5 -o /dev/null "$HEALTHZ_URL"; then return 0; fi
        if ((i < HEALTHZ_ESSAIS)); then sleep "$HEALTHZ_DELAI_S"; fi
    done
    return 1
}

redemarrer() {  # vrai si tout est actif, le reste, si le contrôleur est en ligne sur MQTT
                # et si l'API répond sur /healthz (chacun s'il est déployé)
    local fin=$((SECONDS + ATTENTE_S))
    sudo systemctl restart "${SERVICES[@]}" || return 1
    until tous_actifs; do
        ((SECONDS < fin)) || { echo "services non actifs après $ATTENTE_S s" >&2; return 1; }
        sleep 1
    done
    sleep "$STABLE_S"
    tous_actifs || { echo "un service s'est arrêté après son démarrage" >&2; return 1; }
    if deploye "$CONTROLEUR"; then
        # Le statut est retenu : `offline` (dernière volonté) si le contrôleur est tombé.
        until [[ $(mosquitto_sub -h localhost "${MQTT_AUTH[@]}" -t "$STATUS_TOPIC" -C 1 -W 5 2>/dev/null) == online ]]; do
            ((SECONDS < fin)) || { echo "contrôleur absent de MQTT ($STATUS_TOPIC)" >&2
                ((${#MQTT_AUTH[@]})) || echo "broker avec mots de passe : exporter SERREIA_MQTT_USER et SERREIA_MQTT_PASSWORD (docs/25)" >&2
                return 1; }
            sleep 1
        done
    fi
    if deploye "$API"; then
        api_saine || { echo "API en échec sur $HEALTHZ_URL après $HEALTHZ_ESSAIS essais" >&2; return 1; }
    fi
}

mettre_en_service() {  # <version> <version à rétablir en échec, ou vide>
    basculer current "$1"
    redemarrer && return
    echo "échec de $1" >&2
    if [[ -z $2 ]]; then
        rm "$PREFIX/current"  # sinon la même commande, relancée, répondrait « déjà en service »
        die "$1 ne démarre pas, et aucune version précédente à rétablir : corriger puis relancer"
    fi
    basculer current "$2"
    redemarrer || die "RETOUR ARRIÈRE EN ÉCHEC : intervenir sur le Pi"
    die "$1 annulée, $2 en service"
}

elaguer() {  # garde current, precedent et les plus récentes, $GARDER en tout
    local cur prec d reste=$((GARDER - 2))
    cur=$(version_de current)
    prec=$(version_de precedent)
    while IFS= read -r d; do
        [[ $d == "$cur" || $d == "$prec" ]] && continue
        if ((reste > 0)); then reste=$((reste - 1)); else rm -rf "${PREFIX:?}/releases/$d"; fi
    done < <(ls -1t "$PREFIX/releases")
}

main() {
    local version="" depuis="" rollback=0 etat=0
    while (($#)); do
        case $1 in
            --depuis) depuis=$(realpath "${2:?--depuis demande un dossier}"); shift ;;
            --rollback) rollback=1 ;;
            --etat) etat=1 ;;
            -*) die "option inconnue $1" ;;
            *) version=${1#v} ;;
        esac
        shift
    done
    mkdir -p "$PREFIX/releases"
    local avant
    avant=$(version_de current)
    if ((etat)); then
        echo "en service : ${avant:-aucune}"
        echo "précédente : $(version_de precedent)"
        return
    fi
    if deploye "$CONTROLEUR"; then
        command -v mosquitto_sub >/dev/null || die "mosquitto_sub absent : sudo apt install mosquitto-clients"
    fi
    if deploye "$API"; then command -v curl >/dev/null || die "curl absent : sudo apt install curl"; fi

    if ((rollback)); then
        local prec
        prec=$(version_de precedent)
        [[ -n $prec && -d $PREFIX/releases/$prec ]] || die "aucune version précédente installée"
        mettre_en_service "$prec" "$avant"
        if [[ -n $avant ]]; then basculer precedent "$avant"; fi
        echo "en service : $prec"
        return
    fi

    [[ -n $version ]] || die "usage : edge/install_release.sh vX.Y.Z [--depuis dossier] | --rollback | --etat"
    [[ $version =~ ^[0-9][0-9A-Za-z.+_-]*$ ]] || die "version invalide : $version"
    [[ $version != "$avant" ]] || die "$version est déjà en service"
    WHEEL=serreia-$version-py3-none-any.whl
    FRONT=serreia-front-$version.tar.gz

    # Tout ce qui peut être refusé l'est avant de toucher à la version en service.
    TMP=$(mktemp -d "$PREFIX/.telechargement.XXXXXX")
    trap 'rm -rf "$TMP"' EXIT
    obtenir "$version" "$TMP" "$depuis"
    verifier "$TMP"
    if ! installer "$version" "$TMP"; then
        rm -rf "${PREFIX:?}/releases/$version"
        die "installation de $version impossible, rien n'a changé"
    fi
    completer_site "$TMP/$WHEEL"

    mettre_en_service "$version" "$avant"
    if [[ -n $avant ]]; then basculer precedent "$avant"; fi
    elaguer
    echo "en service : $version${avant:+ (précédente : $avant, edge/install_release.sh --rollback)}"
}

# Lu en entier avant d'être exécuté : le script d'une release peut être élagué en cours de route.
main "$@"
exit
