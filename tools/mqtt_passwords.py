"""Password file of the broker (docs/18 M2): one account per `user` of backend/mosquitto/acl.

    python -m tools.mqtt_passwords [--acl backend/mosquitto/acl] [--dir backend/mosquitto]
                                   [--renouveler] [--pont serveur[:port] [--pont-tls]]

Writes, in `--dir` (both ignored by git):
- `passwd`: the password_file of mosquitto (PBKDF2-SHA512 hashes, the `$7$` format of
  mosquitto_passwd, so no mosquitto install is needed);
- `credentials.env`: the passwords in clear, mode 0600, as the variables read by the
  clients (`SERREIA_MQTT_<ROLE>_USER` / `_PASSWORD`, edge/publisher.py); the ESP32 nodes take
  theirs in firmware/include/secrets.h (MQTT_USER, MQTT_PASSWORD);
- `pont.conf`, mode 0600, with `--pont`: the bridge of the Pi's mosquitto to the broker of the
  server, from the template edge/mosquitto/pont.conf (mosquitto reads no variable).

The password of an account comes from `SERREIA_MQTT_<ROLE>_PASSWORD` when set, else from the
existing credentials.env (a new run keeps the passwords), else it is drawn at random;
`--renouveler` draws them all again (except those given by the environment).
"""

import argparse
import base64
import hashlib
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACL = ROOT / "backend" / "mosquitto" / "acl"
PONT = ROOT / "edge" / "mosquitto" / "pont.conf"
PONT_USER = "pont"
ITERATIONS = 101  # mosquitto_passwd default (mosquitto 2.0)
SALT_LEN = 12

Rule = tuple[str, str]  # (access: read | write | readwrite | deny, topic filter)


def parse_acl(text: str) -> tuple[dict[str, list[Rule]], list[Rule]]:
    """(rules per user, `pattern` rules) of a mosquitto acl_file. Rules before the first
    `user` line (anonymous clients) are kept under the key ""."""
    users: dict[str, list[Rule]] = {}
    patterns: list[Rule] = []
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        rest = rest.strip()
        if word == "user":
            current = rest
            users.setdefault(current, [])
            continue
        if word not in ("topic", "pattern"):
            raise ValueError(f"ligne d'ACL inconnue : {raw!r}")
        access, _, topic = rest.partition(" ")
        if access not in ("read", "write", "readwrite", "deny"):
            access, topic = "readwrite", rest
        rule = (access, topic.strip())
        if word == "pattern":
            patterns.append(rule)
        else:
            users.setdefault(current, []).append(rule)
    return users, patterns


def allowed(acl: tuple[dict[str, list[Rule]], list[Rule]], user: str, access: str, topic: str):
    """Whether `user` may `access` (read or write) the concrete `topic`, as mosquitto decides
    it: a matching `deny` wins, otherwise any matching grant (topic or pattern) allows."""
    from paho.mqtt.client import topic_matches_sub

    users, patterns = acl
    rules = list(users.get(user, []))
    rules += [(a, t.replace("%u", user)) for a, t in patterns if "%c" not in t]
    matching = [a for a, t in rules if topic_matches_sub(t, topic)]
    if "deny" in matching:
        return False
    return any(a in (access, "readwrite") for a in matching)


def accounts(acl_path: Path = ACL) -> list[str]:
    users, _ = parse_acl(acl_path.read_text())
    return [u for u in users if u]


def env_name(user: str) -> str:
    return "SERREIA_MQTT_" + re.sub(r"[^A-Z0-9]", "_", user.upper())


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash in the `$7$` format of mosquitto_passwd (PBKDF2-SHA512)."""
    salt = salt if salt is not None else secrets.token_bytes(SALT_LEN)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, ITERATIONS)
    b64 = base64.b64encode
    return f"$7${ITERATIONS}${b64(salt).decode()}${b64(digest).decode()}"


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            out[key.strip()] = value.strip()
    return out


def passwords(users: list[str], previous: dict[str, str], env=os.environ, renew=False):
    out = {}
    for user in users:
        key = env_name(user) + "_PASSWORD"
        if env.get(key):
            out[user] = env[key]
        elif not renew and previous.get(key):
            out[user] = previous[key]
        else:
            out[user] = secrets.token_urlsafe(24)
    return out


def write_files(out_dir: Path, creds: dict[str, str]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    passwd = out_dir / "passwd"
    passwd.write_text("".join(f"{u}:{hash_password(p)}\n" for u, p in creds.items()))
    # Read by the mosquitto user of the container (not the owner of the file).
    passwd.chmod(0o644)
    lines = ["# Generated by tools/mqtt_passwords.py: secret, not versioned."]
    for u, p in creds.items():
        lines += [f"{env_name(u)}_USER={u}", f"{env_name(u)}_PASSWORD={p}"]
    write_secret(out_dir / "credentials.env", "\n".join(lines) + "\n")


def write_secret(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    path.chmod(0o600)


def bridge_conf(address: str, password: str, tls: bool = False, template: Path = PONT) -> str:
    """Configuration of the bridge for `address`: `host` or `host:port` (default port: 1883,
    8883 with `tls`)."""
    host, sep, port = address.partition(":")
    port = port if sep else ("8883" if tls else "1883")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", host) or not port.isdecimal():
        raise ValueError(f"adresse du serveur invalide : {address!r} (attendu : hôte[:port])")
    if not password or re.search(r"\s", password):  # one word per value in mosquitto.conf
        raise ValueError("mot de passe du pont vide ou avec une espace")
    text = template.read_text()
    if tls:
        text = text.replace("#TLS# ", "")
    return text.replace("@ADRESSE@", f"{host}:{port}").replace("@MOT_DE_PASSE@", password)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--acl", type=Path, default=ACL)
    parser.add_argument("--dir", type=Path, default=ACL.parent, help="passwd, credentials.env")
    parser.add_argument("--renouveler", action="store_true", help="nouveaux mots de passe")
    parser.add_argument("--pont", metavar="SERVEUR[:PORT]", help="écrit aussi pont.conf")
    parser.add_argument("--pont-tls", action="store_true", help="pont en TLS (port 8883)")
    args = parser.parse_args(argv)
    users = accounts(args.acl)
    previous = read_env(args.dir / "credentials.env")
    creds = passwords(users, previous, renew=args.renouveler)
    pont = None
    if args.pont:
        try:
            pont = bridge_conf(args.pont, creds[PONT_USER], args.pont_tls)
        except ValueError as e:
            parser.error(str(e))
    write_files(args.dir, creds)
    print(f"{len(users)} comptes : {', '.join(users)}")
    print(f"{args.dir / 'passwd'} et {args.dir / 'credentials.env'} écrits")
    if pont is not None:
        write_secret(args.dir / "pont.conf", pont)
        print(f"{args.dir / 'pont.conf'} écrit : à copier dans /etc/mosquitto/conf.d/ du Pi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
