#!/usr/bin/env bash
# Mise à jour du Pi (docs/05 §6) : code sur un tag, dépendances, modèle, redémarrage des
# trois services, contrôle de santé, et retour automatique à la version précédente en échec.
# Contrôle de santé : services actifs (systemctl) et stables, contrôleur `online` sur MQTT
# s'il est déployé, et `GET /healthz` de l'API (curl) si elle est déployée (docs/18 A5).
#
#   edge/deploy.sh                            # dernier tag publié
#   edge/deploy.sh --tag v0.4                 # un tag précis
#   edge/deploy.sh /chemin/clf-effb0-v3       # + nouveau bundle (manifest.json, HEF, porte.json)
#   edge/deploy.sh --rollback                 # revenir à la version d'avant
#
# Bundle : copié dans edge/models/<version>, puis `current` bascule dessus. Il doit porter le
# résultat de la porte anti-régression (docs/05 §5), calculé sur le PC contre le modèle en
# service, sur le jeu de serre figé :
#   python -m vision.export.evaluate_backend --reference onnx:edge/models/<en service> \
#       --candidate onnx:edge/models/<nouveau> --sources serre --splits gel --max-drop 0 \
#       --out edge/models/<nouveau>/porte.json
# `--sans-porte` l'ignore (à réserver au cas où ce jeu n'existe pas encore). Sans modèle en
# service, rien à comparer : la porte n'est pas demandée.
#
# Variables : SERREIA_DEPLOY_SERVICES (unités systemd séparées par des espaces, les trois du
# Pi par défaut ; ajouter serreia-api là où l'API tourne), SERREIA_HEALTHZ_URL
# (http://127.0.0.1:8000/healthz), HEALTHZ_ESSAIS (10) et HEALTHZ_DELAI_S (3).
set -euo pipefail

read -ra SERVICES <<<"${SERREIA_DEPLOY_SERVICES:-serreia-controller serreia-camera serreia-vision-alerts}"
CONTROLEUR=serreia-controller
API=serreia-api
HEALTHZ_URL=${SERREIA_HEALTHZ_URL:-http://127.0.0.1:8000/healthz}
HEALTHZ_ESSAIS=${HEALTHZ_ESSAIS:-10}
HEALTHZ_DELAI_S=${HEALTHZ_DELAI_S:-3}
STATUS_TOPIC=serre/pi-controller/status
# Compte MQTT de lecture (docs/18 M2) : SERREIA_MQTT_USER / SERREIA_MQTT_PASSWORD, sinon anonyme.
MQTT_AUTH=(${SERREIA_MQTT_USER:+-u "$SERREIA_MQTT_USER" -P "${SERREIA_MQTT_PASSWORD:-}"})
MODELS=edge/models
STATE=edge/.deploy                # version précédente : tag ou commit, puis modèle
ATTENTE_S=${ATTENTE_S:-90}        # délai pour que tout soit actif
STABLE_S=${STABLE_S:-10}          # … et le reste (un service qui plante en boucle est « actif »)

die() { echo "deploy : $*" >&2; exit 1; }

version_code() { git describe --tags --exact-match 2>/dev/null || git rev-parse HEAD; }
version_modele() { if [[ -L $MODELS/current ]]; then basename "$(readlink "$MODELS/current")"; fi; }

installer_code() {  # <tag ou commit>
    git checkout --quiet --detach "$1"
    uv sync --extra edge --extra controle
}

basculer_modele() {  # <version> : remplacement atomique du lien
    ln -sfn "$1" "$MODELS/.current.tmp"
    mv -T "$MODELS/.current.tmp" "$MODELS/current"
}

porte() {  # <bundle> <version> <modèle en service>
    [[ -f $1/porte.json ]] || die "pas de porte.json dans $1 : lancer la porte anti-régression (voir l'en-tête)"
    python3 - "$1/porte.json" "$2" "$3" <<'PY' || die "porte anti-régression non passée"
import json
import sys

path, version, en_service = sys.argv[1:]
r = json.load(open(path, encoding="utf-8"))
pb = []
if r.get("ok") is not True:
    pb.append("le candidat perd en précision")
if r.get("candidat") != version:
    pb.append(f"calculée pour {r.get('candidat')}, pas {version}")
if r.get("reference") != en_service:
    pb.append(f"comparée à {r.get('reference')}, pas au modèle en service {en_service}")
if r.get("max_drop") != 0 or "gel" not in (r.get("splits") or []):
    pb.append("calculée sans --splits gel --max-drop 0")
for p in pb:
    print("porte :", p, file=sys.stderr)
sys.exit(bool(pb))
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
            ((SECONDS < fin)) || { echo "contrôleur absent de MQTT ($STATUS_TOPIC)" >&2; return 1; }
            sleep 1
        done
    fi
    if deploye "$API"; then
        api_saine || { echo "API en échec sur $HEALTHZ_URL après $HEALTHZ_ESSAIS essais" >&2; return 1; }
    fi
}

revenir() {  # <code> <modèle ou vide>
    echo "retour à $1${2:+ (modèle $2)}" >&2
    installer_code "$1"
    if [[ -n $2 ]]; then basculer_modele "$2"; else rm -f "$MODELS/current"; fi
    redemarrer
}

main() {
    local tag="" bundle="" rollback=0 sans_porte=0
    while (($#)); do
        case $1 in
            --tag) tag=${2:?--tag demande un nom}; shift ;;
            --rollback) rollback=1 ;;
            --sans-porte) sans_porte=1 ;;
            -*) die "option inconnue $1" ;;
            *) bundle=${1%/} ;;
        esac
        shift
    done
    cd "$(dirname "$0")/.."
    if deploye "$CONTROLEUR"; then
        command -v mosquitto_sub >/dev/null || die "mosquitto_sub absent : sudo apt install mosquitto-clients"
    fi
    if deploye "$API"; then
        command -v curl >/dev/null || die "curl absent : sudo apt install curl"
    fi
    local avant_code avant_modele version=""
    avant_code=$(version_code)
    avant_modele=$(version_modele)

    if ((rollback)); then
        [[ -f $STATE/precedent ]] || die "aucune version précédente notée"
        local code="" modele=""
        { read -r code; read -r modele || true; } <"$STATE/precedent"
        revenir "$code" "$modele" || die "la version précédente ne démarre pas non plus"
        printf '%s\n%s\n' "$avant_code" "$avant_modele" >"$STATE/precedent"
        echo "en service : $code${modele:+, modèle $modele}"
        return
    fi

    # Tout ce qui peut être refusé l'est avant de toucher à la version en service.
    if [[ -n $bundle ]]; then
        bundle=$(realpath "$bundle")
        version=$(basename "$bundle")
        [[ -f $bundle/manifest.json ]] || die "pas de manifest.json dans $bundle"
        [[ $version != "$avant_modele" ]] || die "$version est déjà en service : changer de nom de version"
        if [[ -n $avant_modele ]] && ! ((sans_porte)); then
            porte "$bundle" "$version" "$avant_modele"
        fi
    fi
    git fetch --quiet --tags
    [[ -n $tag ]] || tag=$(git tag --sort=-v:refname | head -n 1)
    [[ -n $tag ]] || die "aucun tag : en publier un (git tag v0.1 && git push --tags)"
    git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null || die "tag inconnu $tag"

    mkdir -p "$STATE" "$MODELS"
    local ok=1
    if installer_code "$tag"; then
        if [[ -n $version ]]; then
            if [[ $bundle != "$(realpath -m "$MODELS/$version")" ]]; then
                rsync -a --delete "$bundle/" "$MODELS/$version/" || ok=0
            fi
            if ((ok)); then basculer_modele "$version"; fi
        fi
        if ((ok)); then redemarrer || ok=0; fi
    else
        ok=0
    fi
    if ! ((ok)); then
        echo "échec de $tag${version:+ (modèle $version)}" >&2
        revenir "$avant_code" "$avant_modele" || die "RETOUR ARRIÈRE EN ÉCHEC : intervenir sur le Pi"
        die "mise à jour annulée, version précédente en service"
    fi
    printf '%s\n%s\n' "$avant_code" "$avant_modele" >"$STATE/precedent"
    echo "en service : $tag${version:+, modèle $version}"
}

# Lu en entier avant d'être exécuté : `git checkout` remplace ce fichier en cours de route.
main "$@"
exit
