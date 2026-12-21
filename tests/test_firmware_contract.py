"""The firmware (C++, not compiled here) speaks the MQTT contract of common/mqtt: same
sensor types, physical ranges and units, actuator names, topic shapes (docs/06 §3)."""

import configparser
import re
from pathlib import Path

import pytest

from common.mqtt import Actuator, SensorType, parse_topic
from edge.controller.config import load_greenhouse
from sim.nodes import CMD_MAX_AGE_S, DOSE_MAX_S, PUMP_MAX_S
from tools.gen_firmware_tables import generated

FW = Path(__file__).resolve().parents[1] / "firmware"


def sources() -> str:
    """Our own sources (not the libraries PlatformIO downloads in .pio/)."""
    files = [p for d in ("include", "lib", "src") for p in sorted((FW / d).rglob("*"))]
    return "\n".join(p.read_text() for p in files if p.suffix in (".h", ".cpp"))


def node_envs() -> dict[str, dict]:
    """PlatformIO environments of the nodes, by NODE_ID: env, role, zone and -D flags."""
    ini = configparser.ConfigParser(
        interpolation=None, comment_prefixes=(";",), inline_comment_prefixes=(";",)
    )
    ini.read_string((FW / "platformio.ini").read_text())

    def option(section: str, key: str) -> str | None:
        while section is not None:
            if key in ini[section]:
                return ini[section][key]
            section = ini[section].get("extends")
        return None

    out = {}
    for section in ini.sections():
        flags = dict(
            re.findall(r'-D(\w+)(?:=\\?"?([\w-]+))?', option(section, "build_flags") or "")
        )
        if not section.startswith("env:") or "NODE_ID" not in flags:
            continue
        assert flags["NODE_ID"] not in out, "two environments with the same NODE_ID"
        role = re.fullmatch(r"\+<(\w+)/>", option(section, "build_src_filter"))[1]
        env = section.removeprefix("env:")
        out[flags["NODE_ID"]] = dict(env=env, role=role, zone=flags["NODE_ZONE"], flags=flags)
    default = re.split(r",\s*", ini["platformio"]["default_envs"])
    assert sorted(default) == sorted(n["env"] for n in out.values())  # all compiled by the CI
    return out


def wired_pins(zone: str) -> list[tuple[str, str, str, bool]]:
    """(zone, type, pin, pwm) of the ACTUATOR_PINS block compiled with ACTUATORS_<ZONE>."""
    text = (FW / "include/node_config.h").read_text()
    start = text.index(f"if defined(ACTUATORS_{zone.upper()})\n#define ACTUATOR_PINS")
    block = re.split(r"\n#e(?:lif|lse|ndif)", text[start:])[0]
    rows = re.findall(r'\{"(z\d+)", "(\w+)", (D\d+), (true|false)\}', block)
    return [(z, t, pin, pwm == "true") for z, t, pin, pwm in rows]


@pytest.mark.parametrize("path,text", generated().items(), ids=lambda x: getattr(x, "name", ""))
def test_generated_tables_are_committed(path, text):
    """docs/18 M4: ranges.h and contract.h come from common/mqtt (make firmware-tables)."""
    assert path.read_text() == text, f"{path.name} : relancer make firmware-tables"


def test_firmware_uses_the_generated_tables():
    text = (FW / "lib/serre_logic/src/command.h").read_text()
    assert '#include "contract.h"' in text
    assert not re.search(r'"pompe_\w+"', text)  # no actuator list left by hand
    assert "kContractVersion" in text  # unknown version refused (docs/18 M1)


def test_published_sensor_types_exist():
    used = set(re.findall(r'publishReading\("(\w+)"', sources()))
    assert used >= {
        "temperature",
        "humidite",
        "pression",
        "lux",
        "co2",
        "presence",
        "humidite_sol",
        "ph",
        "ec",
        "temp_eau",
        "niveau_cuve",
    }
    assert used <= {s.value for s in SensorType}


def test_payloads_carry_the_contract_version():
    """docs/18 M1: readings (serre_node.cpp) and states (actionneurs) publish `v`."""
    assert 'doc["v"] = kContractVersion;' in (FW / "lib/serre_net/src/serre_node.cpp").read_text()
    main = (FW / "src/actionneurs/main.cpp").read_text()
    assert 'doc["v"] = serre::kContractVersion;' in main


def test_stale_command_limit_matches_the_simulator():
    """docs/18 M3: the firmware and sim/nodes.py refuse the same commands as « périmées »."""
    text = (FW / "lib/serre_logic/src/command.h").read_text()
    assert float(re.search(r"kMaxCommandAgeS = (\d+);", text)[1]) == CMD_MAX_AGE_S
    main = (FW / "src/actionneurs/main.cpp").read_text()
    assert "serre::checkFreshness(c, node.timeValid()" in main


def test_every_node_of_serre_yaml_has_its_environment():
    """docs/18 O5: serre.yaml and platformio.ini declare the same nodes, in the same zones."""
    cfg, envs = load_greenhouse().cfg, node_envs()
    declared = {(e.noeud, e.zone) for e in [*cfg.actionneurs, *cfg.capteurs]}
    assert declared == {(node, e["zone"]) for node, e in envs.items()}
    assert {a.noeud for a in cfg.actionneurs} == {
        node for node, e in envs.items() if e["role"] == "actionneurs"
    }


def test_air_nodes_have_the_sensors_of_serre_yaml():
    cfg = load_greenhouse().cfg
    air = {node: e for node, e in node_envs().items() if e["role"] == "air"}
    assert set(air) == {"esp32-01", "esp32-05"}
    for node, env in air.items():
        models = {c.modele for c in cfg.capteurs if c.noeud == node}
        assert models >= {"SHT41", "BMP280", "GY-302"}  # always read by src/air
        assert env["flags"]["HAS_SCD41"] == str(int("SCD41" in models)), node
        assert env["flags"]["HAS_LD2450"] == str(int("HLK-LD2450" in models)), node


@pytest.mark.parametrize("zone", ["z1", "z2"])
def test_actuator_pins_match_serre_yaml(zone):
    cfg = load_greenhouse().cfg
    (env,) = [e for e in node_envs().values() if (e["role"], e["zone"]) == ("actionneurs", zone)]
    assert f"ACTUATORS_{zone.upper()}" in env["flags"]
    wired = wired_pins(zone)
    assert {(z, t, pwm) for z, t, _, pwm in wired} == {
        (a.zone, a.type.value, a.commande == "pwm") for a in cfg.actionneurs if a.zone == zone
    }
    pins = [pin for _, _, pin, _ in wired]
    text = (FW / "include/node_config.h").read_text()
    pins.append(re.search(r"#define PUMP_FLOAT_PIN (D\d+)", text)[1])
    assert len(set(pins)) == len(pins)  # one use per pin, the float switch included
    assert "D6" not in pins  # UART0 TX: boot messages would pulse the output


def test_pump_durations_fit_the_firmware_limits():
    """A `duree_max_s` above the limit of the node would have its orders refused."""
    text = (FW / "include/node_config.h").read_text()
    dose = float(re.search(r"#define MAX_DOSE_S ([\d.]+)f", text)[1])
    assert dose == DOSE_MAX_S
    pump = float(re.search(r"#define MAX_PUMP_S ([\d.]+)f", text)[1])
    assert pump == PUMP_MAX_S
    pumps = [
        a for a in load_greenhouse().cfg.actionneurs if a.type.is_pump and not a.type.is_dosing
    ]
    assert pumps and pump >= max(a.duree_max_s for a in pumps)  # docs/18 M4
    for a in load_greenhouse().cfg.actionneurs:
        if a.type.is_pump:
            assert a.duree_max_s <= (dose if a.type.is_dosing else PUMP_MAX_S), a.id


def test_degraded_nft_cycle_matches_serre_yaml():
    """Without the Pi, z2 keeps the circulation of its NFT channel (the roots dry quickly)."""
    text = (FW / "include/node_config.h").read_text()
    z2 = text[text.index("#define DEGRADED_VENT_MIN") :].split("#else")[0]
    pump = load_greenhouse().cfg.actuator("z2", Actuator.POMPE_NUTRI)
    assert int(re.search(r"DEGRADED_CYCLE_S (\d+)", z2)[1]) == pump.delai_min_s
    assert int(re.search(r"DEGRADED_CYCLE_ON_S (\d+)", z2)[1]) == pump.duree_s


def test_ota_password_has_no_default():
    example = (FW / "include/secrets.example.h").read_text()
    assert not re.search(r"^\s*#define OTA_PASSWORD", example, re.M)
    node = (FW / "lib/serre_net/src/serre_node.cpp").read_text()
    assert re.search(r"#ifndef OTA_PASSWORD\n#error", node)


def test_tls_of_the_nodes_is_an_option_that_verifies_the_broker():
    """docs/18 M2: off by default, never without the CA, an attempt shorter than the watchdog
    (static_assert)."""
    example = (FW / "include/secrets.example.h").read_text()
    assert re.search(r"^#define MQTT_TLS 0$", example, re.M)
    node = (FW / "lib/serre_net/src/serre_node.cpp").read_text()
    assert "netClient.setCACert(kMqttCaCert);" in node
    assert "setInsecure" not in sources()
    assert re.search(r'#if !__has_include\("mqtt_ca.h"\)\n#error', node)


SAMPLES = {"capteur": "temperature", "etat": "ventilo", "cmd": "ventilo"}


def test_topic_formats_and_limits():
    src = sources()
    formats = set(re.findall(r'"(serre/%s/[^"]+)"', src))
    assert formats == {
        "serre/%s/status",
        "serre/%s/capteur/%s",
        "serre/%s/etat/%s",
        "serre/%s/cmd/#",
        "serre/%s/capteur/niveau_cuve",
        "serre/%s/capteur/temperature",
    }
    for f in formats:
        kind = f.split("/")[2]
        node_or_zone = "esp32-01" if kind == "status" else "z1"
        topic = f.replace("%s", node_or_zone, 1).replace("%s", SAMPLES.get(kind, ""))
        parse_topic(topic.replace("#", "ventilo"))
    assert '"offline"' in src and '"online"' in src  # LWT and connection status
    limit = re.search(r"#define MAX_PUMP_S ([\d.]+)f", src)
    assert float(limit.group(1)) == PUMP_MAX_S  # the simulator emulates the same limit


def test_heating_limit_is_the_same_everywhere():
    """docs/18 C1: node, controller and simulator cut the heating after the same delay."""
    import re
    from pathlib import Path

    from edge.controller.config import CHAUFFAGE_MAX_S, load_greenhouse
    from sim.nodes import HEAT_MAX_S

    header = Path(__file__).resolve().parents[1] / "firmware/include/node_config.h"
    limit = float(re.search(r"#define MAX_HEAT_S ([\d.]+)f", header.read_text())[1])
    assert limit == CHAUFFAGE_MAX_S == HEAT_MAX_S
    heaters = [a for a in load_greenhouse().cfg.actionneurs if a.type == "chauffage"]
    assert heaters and all(a.marche_max_s <= limit for a in heaters)
