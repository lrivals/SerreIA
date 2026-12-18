#!/usr/bin/env bash
# TLS of the broker (docs/18 M2, optional): self-signed CA and server certificate.
#   tools/mqtt_certs.sh [nom DNS ou IP du broker…]     # défaut : localhost
# Writes backend/mosquitto/certs/ (ignored by git): ca.crt (to give to the clients,
# SERREIA_MQTT_CA), serveur.crt, serveur.key; then uncomment the listener 8883 of
# backend/mosquitto.conf. The ESP32 nodes stay on 1883 (LAN), see docs/05 §6.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=${MQTT_CERTS_DIR:-backend/mosquitto/certs}
JOURS=3650
mkdir -p "$DIR"
noms=("${@:-localhost}")
san=""
for n in "${noms[@]}"; do
    if [[ $n =~ ^[0-9.]+$ ]]; then san+="IP:$n,"; else san+="DNS:$n,"; fi
done
san=${san%,}

openssl req -x509 -newkey rsa:2048 -nodes -days "$JOURS" -subj "/CN=SerreIA CA" \
    -keyout "$DIR/ca.key" -out "$DIR/ca.crt" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=${noms[0]}" \
    -keyout "$DIR/serveur.key" -out "$DIR/serveur.csr" 2>/dev/null
openssl x509 -req -in "$DIR/serveur.csr" -CA "$DIR/ca.crt" -CAkey "$DIR/ca.key" \
    -CAcreateserial -days "$JOURS" -extfile <(printf "subjectAltName=%s" "$san") \
    -out "$DIR/serveur.crt" 2>/dev/null
rm -f "$DIR/serveur.csr" "$DIR/ca.srl"
chmod 600 "$DIR/ca.key"
chmod 644 "$DIR/serveur.key"  # read by the mosquitto user of the container
echo "$DIR : ca.crt, serveur.crt, serveur.key ($san)"
