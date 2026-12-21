#!/usr/bin/env bash
# HTTPS proxy of the UI for the phones of the LAN (docs/18 U6), Caddy in Docker.
#   tools/https.sh up [nom ou IP du PC]     # défaut : <hostname>.local (make https-up HOTE=…)
#   tools/https.sh ca                       # racine.crt, à installer sur le téléphone
#   tools/https.sh down
# The API stays on 127.0.0.1:8000: the proxy opens it to the LAN, so it is refused while the API
# answers without a password. Ports: SERREIA_HTTPS_PORT (8443), SERREIA_API_PORT (8000).
set -euo pipefail
cd "$(dirname "$0")/.."
export SERREIA_HTTPS_PORT=${SERREIA_HTTPS_PORT:-8443} SERREIA_API_PORT=${SERREIA_API_PORT:-8000}
RACINE=backend/caddy/racine.crt
compose() { docker compose -f backend/docker-compose.yml --profile https "$@"; }

ca() {
    for _ in $(seq 20); do
        if compose cp https:/data/caddy/pki/authorities/local/root.crt "$RACINE" 2>/dev/null; then
            echo "certificat racine : $RACINE (à installer une fois sur chaque téléphone, docs/12 §1)"
            return
        fi
        sleep 0.5
    done
    echo "certificat racine absent : docker compose -f backend/docker-compose.yml logs https" >&2
    exit 1
}

case ${1:-} in
up)
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 \
        "http://127.0.0.1:$SERREIA_API_PORT/api/serres" || true)
    case $code in
    401) ;;
    000) echo "API absente de 127.0.0.1:$SERREIA_API_PORT : la lancer d'abord (make api)" >&2; exit 1 ;;
    2*) echo "API ouverte sans mot de passe : la relancer avec SERREIA_UI_PASSWORD" >&2; exit 1 ;;
    *) echo "réponse inattendue de l'API ($code)" >&2; exit 1 ;;
    esac
    export SERREIA_HTTPS_HOTE=${2:-$(hostname).local}
    compose up -d --no-deps https
    ca
    echo "interface : https://$SERREIA_HTTPS_HOTE:$SERREIA_HTTPS_PORT"
    ;;
ca) ca ;;
down) compose rm -sf https ;;
*) echo "usage : tools/https.sh up [nom ou IP] | ca | down" >&2; exit 2 ;;
esac
