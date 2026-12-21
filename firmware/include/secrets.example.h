// Copier en secrets.h (ignoré par git) et renseigner.
#pragma once

#define WIFI_SSID "serre"
#define WIFI_PASSWORD "changeme"
#define MQTT_HOST "192.168.1.10"  // le Pi (mosquitto)
#define MQTT_PORT 1883
// Chiffrement (facultatif, docs/05 §6) : 1, MQTT_PORT 8883, et mqtt_ca.h copié dans include/.
#define MQTT_TLS 0
#define MQTT_USER ""              // vide : sans authentification ; sinon l'id du nœud (docs/05 §6)
#define MQTT_PASSWORD ""
// Obligatoire, 12 caractères au moins, sans valeur par défaut : la compilation échoue sinon.
// #define OTA_PASSWORD ""
// Fuseau POSIX (heure locale du programme horaire du mode dégradé).
#define TZ_POSIX "CET-1CEST,M3.5.0,M10.5.0/3"
#define NTP_SERVER "pool.ntp.org"  // ou l'adresse du Pi s'il sert NTP (chrony)
// Antenne externe U.FL (portée, paroi métallique) : 1 ; céramique intégrée : 0.
#define EXTERNAL_ANTENNA 0
