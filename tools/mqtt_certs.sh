#!/usr/bin/env bash
# TLS of the brokers (docs/18 M2, optional): self-signed CA and server certificate.
#   tools/mqtt_certs.sh [--renouveler] [nom DNS ou IP de chaque broker…]   # défaut : localhost
# Writes backend/mosquitto/certs/ (ignored by git): ca.crt (to give to the clients,
# SERREIA_MQTT_CA), mqtt_ca.h (the same CA for the ESP32 nodes, to copy to firmware/include/),
# serveur.crt, serveur.key; then uncomment the listener 8883 of backend/mosquitto.conf.
# One certificate for the server and the Pi: give the names or addresses of both.
# The CA is kept from one run to the next, since the nodes carry it: a new address only changes
# serveur.crt. --renouveler makes a new CA; every node must then be flashed again.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=${MQTT_CERTS_DIR:-backend/mosquitto/certs}
JOURS=3650
renouveler=
if [[ ${1:-} == --renouveler ]]; then renouveler=1; shift; fi
mkdir -p "$DIR"
noms=("${@:-localhost}")
san=""
for n in "${noms[@]}"; do
    if [[ $n =~ ^[0-9.]+$ ]]; then san+="IP:$n,"; else san+="DNS:$n,"; fi
done
san=${san%,}

if [[ -n $renouveler || ! -e $DIR/ca.crt ]]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days "$JOURS" -subj "/CN=SerreIA CA" \
        -keyout "$DIR/ca.key" -out "$DIR/ca.crt" 2>/dev/null
elif [[ ! -e $DIR/ca.key ]]; then
    echo "$DIR/ca.key absent : le remettre à côté de ca.crt, ou --renouveler (nouvelle CA," \
        "nœuds à reflasher)" >&2
    exit 1
fi
openssl req -newkey rsa:2048 -nodes -subj "/CN=${noms[0]}" \
    -keyout "$DIR/serveur.key" -out "$DIR/serveur.csr" 2>/dev/null
openssl x509 -req -in "$DIR/serveur.csr" -CA "$DIR/ca.crt" -CAkey "$DIR/ca.key" \
    -CAcreateserial -days "$JOURS" -extfile <(printf "subjectAltName=%s" "$san") \
    -out "$DIR/serveur.crt" 2>/dev/null
{
    echo "// CA du broker MQTT, écrite par tools/mqtt_certs.sh : à copier dans firmware/include/."
    echo "#pragma once"
    echo
    echo "static const char kMqttCaCert[] ="
    sed 's/.*/    "&\\n"/; $s/$/;/' "$DIR/ca.crt"
} >"$DIR/mqtt_ca.h"
rm -f "$DIR/serveur.csr" "$DIR/ca.srl"
chmod 600 "$DIR/ca.key"
chmod 644 "$DIR/serveur.key"  # read by the mosquitto user of the container
echo "$DIR : ca.crt, mqtt_ca.h, serveur.crt, serveur.key ($san)"
