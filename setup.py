#!/usr/bin/env python3
"""
Smart Home Box — OS-Agnostic Interactive Setup Wizard
=====================================================
Works on macOS, Linux, and Windows using only the Python 3 standard library.

Usage:
  python3 setup.py                  # Full terminal wizard (.env + optional apps + launch + wire)
  python3 setup.py --web            # Browser-based Web Setup Wizard (http://127.0.0.1:8765)
  python3 setup.py --apps           # Toggle optional add-on apps on/off & apply changes
  python3 setup.py --configure-only # Only configure .env & optional apps without launching
  python3 setup.py --connect-only   # Skip prompts; rotate NPM creds, wire proxies & print info
  python3 setup.py --backup         # Create a timestamped backup archive in ./backups/
"""

from __future__ import annotations

import argparse
import datetime
import getpass
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

STACK_DIR = Path(__file__).resolve().parent
ENV_FILE = STACK_DIR / ".env"
ENV_EXAMPLE = STACK_DIR / ".env.example"
HA_HOST_COMPOSE_FILE = STACK_DIR / "docker-compose.ha-host.yml"
RUSTDESK_PUBKEY_FILE = STACK_DIR / "data" / "rustdesk" / "id_ed25519.pub"

DOCKER_SUBNET = "172.30.0.0/24"
PIHOLE_STATIC_IP = "172.30.0.53"
RUSTDESK_HBBS_STATIC_IP = "172.30.0.120"


def default_ha_network_mode() -> str:
    """Default to host networking on Linux for full LAN IoT discovery; bridge on macOS/Windows."""
    return "host" if platform.system() == "Linux" else "bridge"


def resolve_ha_network_env(mode: str) -> dict[str, str]:
    """Return consistent .env keys for Home Assistant host vs. bridge networking."""
    normalized = "host" if str(mode).strip().lower() == "host" else "bridge"
    if normalized == "host":
        return {
            "HA_NETWORK_MODE": "host",
            "HA_UPSTREAM_HOST": "host.docker.internal",
            "COMPOSE_PATH_SEPARATOR": ":",
            "COMPOSE_FILE": "docker-compose.yml:docker-compose.ha-host.yml",
        }
    return {
        "HA_NETWORK_MODE": "bridge",
        "HA_UPSTREAM_HOST": "homeassistant",
        "COMPOSE_PATH_SEPARATOR": ":",
        "COMPOSE_FILE": "docker-compose.yml",
    }

OPTIONAL_APPS = [
    {
        "profile": "vaultwarden",
        "name": "Vaultwarden",
        "desc": "Bitwarden password manager (~30 MB RAM; needs HTTPS)",
        "ram": "light",
        "direct_url": "http://{host_ip}:8222",
        "proxy": ("vault", "http", "vaultwarden", 80),
        "url": "https://github.com/dani-garcia/vaultwarden",
    },
    {
        "profile": "mealie",
        "name": "Mealie",
        "desc": "Family recipes & meal planner (~120 MB RAM)",
        "ram": "light",
        "direct_url": "http://{host_ip}:9925",
        "proxy": ("recipes", "http", "mealie", 9000),
        "url": "https://mealie.io/",
    },
    {
        "profile": "audiobookshelf",
        "name": "Audiobookshelf",
        "desc": "Audiobooks & podcasts server (~80 MB RAM)",
        "ram": "light",
        "direct_url": "http://{host_ip}:13378",
        "proxy": ("books", "http", "audiobookshelf", 80),
        "url": "https://www.audiobookshelf.org/",
    },
    {
        "profile": "jellyseerr",
        "name": "Jellyseerr",
        "desc": "Family movie/TV request portal for Jellyfin (~120 MB RAM)",
        "ram": "light",
        "direct_url": "http://{host_ip}:5055",
        "proxy": ("requests", "http", "jellyseerr", 5055),
        "url": "https://github.com/fallenbagel/jellyseerr",
    },
    {
        "profile": "paperless",
        "name": "Paperless-ngx",
        "desc": "Document scanner, OCR & PDF archive (~400 MB RAM)",
        "ram": "medium",
        "direct_url": "http://{host_ip}:8010",
        "proxy": ("docs", "http", "paperless", 8000),
        "url": "https://docs.paperless-ngx.com/",
    },
    {
        "profile": "zigbee",
        "name": "Mosquitto + Zigbee2MQTT",
        "desc": "Local MQTT broker & Zigbee hub (~90 MB RAM)",
        "ram": "light",
        "direct_url": "http://{host_ip}:8081",
        "proxy": ("zigbee", "http", "zigbee2mqtt", 8080),
        "url": "https://www.zigbee2mqtt.io/",
    },
    {
        "profile": "scrypted",
        "name": "Scrypted",
        "desc": "Fast HomeKit Secure Video & camera bridge (~150 MB RAM)",
        "ram": "light",
        "direct_url": "https://{host_ip}:10443",
        "proxy": ("scrypted", "http", "scrypted", 11080),
        "url": "https://www.scrypted.app/",
    },
    {
        "profile": "immich",
        "name": "Immich Photos",
        "desc": "Google Photos replacement (4 containers, ~1.5-2 GB RAM)",
        "ram": "heavy",
        "direct_url": "http://{host_ip}:2283",
        "proxy": ("photos", "http", "immich-server", 2283),
        "url": "https://immich.app/",
    },
    {
        "profile": "frigate",
        "name": "Frigate NVR (+ Mosquitto)",
        "desc": "Local AI camera NVR (~500 MB-1.5 GB RAM; best w/ iGPU/Coral)",
        "ram": "heavy",
        "direct_url": "https://{host_ip}:8971",
        "proxy": ("cameras", "https", "frigate", 8971),
        "url": "https://frigate.video/",
    },
]


# -----------------------------------------------------------------------------
# Terminal formatting (auto-disables ANSI when unsupported)
# -----------------------------------------------------------------------------
def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if platform.system() == "Windows":
        # Enable VT100 processing on modern Windows consoles when available
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                return True
        except Exception:
            return bool(os.environ.get("WT_SESSION") or os.environ.get("TERM"))
    return os.environ.get("TERM", "") != "dumb"


USE_COLOR = _supports_color()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def bold(text: str) -> str:
    return _c("1", text)


def cyan(text: str) -> str:
    return _c("36", text)


def green(text: str) -> str:
    return _c("32", text)


def yellow(text: str) -> str:
    return _c("33", text)


def red(text: str) -> str:
    return _c("31", text)


def dim(text: str) -> str:
    return _c("2", text)


def banner(title: str) -> None:
    line = "=" * 75
    print(f"\n{cyan(line)}")
    print(bold(f"  {title}"))
    print(f"{cyan(line)}")


def section(step: int, total: int, title: str) -> None:
    print(f"\n{cyan(f'[{step}/{total}]')} {bold(title)}")
    print(dim("-" * 75))


# -----------------------------------------------------------------------------
# OS-agnostic detection helpers
# -----------------------------------------------------------------------------
def detect_lan_ip() -> str | None:
    """Detect the primary outbound LAN IPv4 without sending any packets."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return None


def derive_lan_cidr(ip_str: str) -> str | None:
    try:
        ip = ipaddress.IPv4Address(ip_str)
        if ip.is_loopback:
            return None
        return str(ipaddress.IPv4Network(f"{ip}/24", strict=False))
    except ValueError:
        return None


def detect_timezone() -> str:
    if os.environ.get("TZ"):
        return os.environ["TZ"]
    # macOS / Linux symlink check (/etc/localtime -> .../zoneinfo/America/Chicago)
    localtime = Path("/etc/localtime")
    try:
        if localtime.is_symlink():
            target = str(localtime.resolve())
            marker = "zoneinfo/"
            if marker in target:
                return target.split(marker, 1)[1]
    except OSError:
        pass
    etc_tz = Path("/etc/timezone")
    try:
        if etc_tz.is_file():
            tz = etc_tz.read_text(encoding="utf-8").strip()
            if tz:
                return tz
    except OSError:
        pass
    return "America/Chicago"


def detect_compose_cmd() -> list[str] | None:
    """Return the available Docker Compose command (`docker compose` or `docker-compose`)."""
    docker_bin = shutil.which("docker")
    if docker_bin:
        try:
            res = subprocess.run(
                [docker_bin, "compose", "version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
            if res.returncode == 0:
                return [docker_bin, "compose"]
        except (OSError, subprocess.SubprocessError):
            pass

    legacy_bin = shutil.which("docker-compose")
    if legacy_bin:
        return [legacy_bin]
    return None


def check_docker_daemon() -> tuple[bool, str]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False, "Docker CLI not found in PATH."
    try:
        res = subprocess.run(
            [docker_bin, "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
        if res.returncode == 0:
            return True, "Docker daemon is running."
        err = (res.stderr or "").strip().splitlines()
        return False, err[-1] if err else "Docker daemon is not responding."
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def check_port_53_linux() -> bool:
    """Return True if something appears to be listening on UDP/TCP port 53 on Linux."""
    if platform.system() != "Linux":
        return False
    for host in ("127.0.0.53", "0.0.0.0"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.bind((host, 53))
        except PermissionError:
            # Non-root cannot bind <1024; check /etc/resolv.conf for systemd-resolved stub
            try:
                resolv = Path("/etc/resolv.conf").read_text(encoding="utf-8", errors="ignore")
                return "127.0.0.53" in resolv
            except OSError:
                return False
        except OSError:
            return True
    return False


# -----------------------------------------------------------------------------
# .env loading & writing
# -----------------------------------------------------------------------------
def parse_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        env[key] = val
    return env


def sanitize_env_value(val: str) -> str:
    """Strip CR/LF characters so user input cannot inject extra lines into .env."""
    return str(val).replace("\r", "").replace("\n", "").strip()


def write_env_file(path: Path, values: dict[str, str]) -> None:
    def g(key: str, default: str = "") -> str:
        return sanitize_env_value(values.get(key, default))

    content = f"""# =============================================================================
# Smart Home Box — Central Environment Configuration
# Generated by setup.py — safe to re-run `python3 setup.py` anytime to update.
# =============================================================================

# Your local timezone (https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)
TZ={g("TZ", "America/Chicago")}

# IPv4 address of your smart home box.
# Keep 127.0.0.1 for testing on this machine; set to your box's static LAN IP
# (e.g. 192.168.1.50) so Pi-hole local DNS, Homepage links, and Jellyfin discovery
# work across every device on your home network.
HOST_IP={g("HOST_IP", "127.0.0.1")}

# Local domain suffix used by Pi-hole DNS & Nginx Proxy Manager
# Core:     home, ha, jellyfin, iptv, pihole, uptime, portainer, proxy,
#           rustdesk, metrics, logs, files, pdf
# Optional: photos, vault, recipes, docs, zigbee, cameras, scrypted, books, requests
LOCAL_DOMAIN={g("LOCAL_DOMAIN", "home.lan")}

# Home Assistant Networking ("host" on Linux enables mDNS/SSDP/Matter/HomeKit/Sonos/Cast
# LAN discovery; "bridge" is used on macOS/Windows Docker Desktop).
HA_NETWORK_MODE={g("HA_NETWORK_MODE", "bridge")}
HA_UPSTREAM_HOST={g("HA_UPSTREAM_HOST", "homeassistant")}
COMPOSE_PATH_SEPARATOR={g("COMPOSE_PATH_SEPARATOR", ":")}
COMPOSE_FILE={g("COMPOSE_FILE", "docker-compose.yml")}

# Pi-hole v6 Web Admin password (also pre-wires the live Pi-hole widget in Homepage!)
PIHOLE_PASSWORD={g("PIHOLE_PASSWORD", "changeme-pihole-password")}

# Pi-hole upstream DNS servers (semicolon-separated) & DNSSEC validation
PIHOLE_UPSTREAM_DNS={g("PIHOLE_UPSTREAM_DNS", "1.1.1.1;9.9.9.9")}
PIHOLE_DNSSEC={g("PIHOLE_DNSSEC", "true")}

# Nginx Proxy Manager credentials (used by Homepage widget & setup.py auto-wiring).
# setup.py automatically rotates NPM's default admin@example.com / changeme login on first boot!
NPM_EMAIL={g("NPM_EMAIL", "admin@example.com")}
NPM_PASSWORD={g("NPM_PASSWORD", "changeme")}

# Host folder containing your Movies/TV library for Jellyfin.
MEDIA_PATH={g("MEDIA_PATH", "./media")}

# Allowed host headers for Homepage dashboard ("*" works with any LAN IP & proxy domain).
HOMEPAGE_ALLOWED_HOSTS={g("HOMEPAGE_ALLOWED_HOSTS", "*")}

# -----------------------------------------------------------------------------
# Tailscale — Private Mesh VPN & Subnet Router
# -----------------------------------------------------------------------------
TS_HOSTNAME={g("TS_HOSTNAME", "smart-home-box")}
TS_AUTHKEY={g("TS_AUTHKEY", "")}
TS_ROUTES={g("TS_ROUTES", DOCKER_SUBNET)}
TS_EXTRA_ARGS={g("TS_EXTRA_ARGS", "")}

# -----------------------------------------------------------------------------
# RustDesk Server — Private Encrypted Remote Desktop (hbbs + hbbr)
# -----------------------------------------------------------------------------
# Relay host advertised by hbbs to clients (defaults to HOST_IP when left blank).
RUSTDESK_RELAY_HOST={g("RUSTDESK_RELAY_HOST", "")}

# -----------------------------------------------------------------------------
# Beszel Agent, Dozzle Log Viewer Auth & Diun Update Notifier
# -----------------------------------------------------------------------------
BESZEL_KEY={g("BESZEL_KEY", "")}
BESZEL_TOKEN={g("BESZEL_TOKEN", "")}
DOZZLE_AUTH_PROVIDER={g("DOZZLE_AUTH_PROVIDER", "none")}
DOZZLE_BIND_IP={g("DOZZLE_BIND_IP", "127.0.0.1")}
DOZZLE_PASSWORD={g("DOZZLE_PASSWORD", "")}
DIUN_SCHEDULE={g("DIUN_SCHEDULE", "0 8 * * *")}
DIUN_DISCORD_WEBHOOK={g("DIUN_DISCORD_WEBHOOK", "")}
DIUN_NTFY_ENDPOINT={g("DIUN_NTFY_ENDPOINT", "https://ntfy.sh")}
DIUN_NTFY_TOPIC={g("DIUN_NTFY_TOPIC", "")}

# -----------------------------------------------------------------------------
# Optional Add-On Apps (Docker Compose Profiles — OFF by default!)
# Toggle interactively anytime with `python3 setup.py --apps`.
# -----------------------------------------------------------------------------
COMPOSE_PROFILES={g("COMPOSE_PROFILES", "")}
IMMICH_VERSION={g("IMMICH_VERSION", "release")}
IMMICH_DB_PASSWORD={g("IMMICH_DB_PASSWORD", "changeme-immich-db")}
IMMICH_UPLOAD_PATH={g("IMMICH_UPLOAD_PATH", "./data/immich/library")}
VAULTWARDEN_SIGNUPS={g("VAULTWARDEN_SIGNUPS", "true")}
PAPERLESS_SECRET_KEY={g("PAPERLESS_SECRET_KEY", "changeme-paperless-secret-key")}
PAPERLESS_ADMIN_USER={g("PAPERLESS_ADMIN_USER", "admin")}
PAPERLESS_ADMIN_PASSWORD={g("PAPERLESS_ADMIN_PASSWORD", "changeme-paperless")}
ZIGBEE_DEVICE={g("ZIGBEE_DEVICE", "/dev/ttyACM0")}
ZIGBEE_AUTH_TOKEN={g("ZIGBEE_AUTH_TOKEN", "")}

# -----------------------------------------------------------------------------
# Optional: Live Homepage API Widgets (uncomment matching labels in docker-compose.yml)
# -----------------------------------------------------------------------------
PORTAINER_API_KEY={g("PORTAINER_API_KEY", "")}
JELLYFIN_API_KEY={g("JELLYFIN_API_KEY", "")}
HA_LONG_LIVED_TOKEN={g("HA_LONG_LIVED_TOKEN", "")}
UPTIME_KUMA_SLUG={g("UPTIME_KUMA_SLUG", "smarthome")}
TS_API_KEY={g("TS_API_KEY", "")}
TS_DEVICE_ID={g("TS_DEVICE_ID", "")}
BESZEL_EMAIL={g("BESZEL_EMAIL", "")}
BESZEL_PASSWORD={g("BESZEL_PASSWORD", "")}
"""
    path.write_text(content, encoding="utf-8")
    if platform.system() != "Windows":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


# -----------------------------------------------------------------------------
# Interactive prompt helpers
# -----------------------------------------------------------------------------
def prompt_text(
    label: str,
    default: str = "",
    hint: str | None = None,
    validator=None,
    allow_empty: bool = False,
) -> str:
    if hint:
        print(dim(f"  {hint}"))
    suffix = f" [{default}]" if default else (" [leave blank for none]" if allow_empty else "")
    while True:
        raw = input(f"  {bold(label)}{suffix}: ").strip()
        value = raw if raw else default
        if not value and not allow_empty:
            print(yellow("  Please enter a value."))
            continue
        if validator and value:
            err = validator(value)
            if err:
                print(yellow(f"  Invalid value: {err}"))
                continue
        return value


def prompt_secret(
    label: str,
    default: str = "",
    hint: str | None = None,
    allow_empty: bool = False,
    offer_generate: bool = False,
) -> str:
    if hint:
        print(dim(f"  {hint}"))
    if default:
        masked = mask_secret(default)
        extra = " (Enter to keep current" + (", 'gen' for random)" if offer_generate else ")")
        prompt_str = f"  {bold(label)} [{masked}]{extra}: "
    else:
        extra = " ('gen' for random, Enter to skip)" if (offer_generate and allow_empty) else (
            " (Enter to leave blank)" if allow_empty else (" ('gen' for random)" if offer_generate else "")
        )
        prompt_str = f"  {bold(label)}{extra}: "

    while True:
        raw = getpass.getpass(prompt_str).strip()
        if offer_generate and raw.lower() == "gen":
            alphabet = string.ascii_letters + string.digits
            generated = "".join(secrets.choice(alphabet) for _ in range(20))
            print(green(f"  Generated strong password: {generated}"))
            return generated
        value = raw if raw else default
        if not value and not allow_empty:
            print(yellow("  Please enter a value."))
            continue
        return value


def prompt_yes_no(label: str, default: bool = True, hint: str | None = None) -> bool:
    if hint:
        print(dim(f"  {hint}"))
    choices = "Y/n" if default else "y/N"
    while True:
        raw = input(f"  {bold(label)} [{choices}]: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print(yellow("  Please answer y or n."))


def mask_secret(val: str) -> str:
    if not val:
        return "(not set)"
    if len(val) <= 6:
        return "*" * len(val)
    return f"{val[:3]}...{val[-3:]}"


def validate_ipv4(val: str) -> str | None:
    try:
        ipaddress.IPv4Address(val)
        return None
    except ValueError:
        return "Must be a valid IPv4 address (e.g., 192.168.1.50 or 127.0.0.1)."


def validate_routes(val: str) -> str | None:
    for part in val.split(","):
        cidr = part.strip()
        if not cidr:
            return "Empty CIDR entry between commas."
        try:
            ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            return f"'{cidr}' is not a valid CIDR subnet (e.g., 172.30.0.0/24 or 192.168.1.0/24)."
    return None


def validate_domain(val: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9.-]+", val) or val.startswith(".") or val.endswith("."):
        return "Use letters, numbers, hyphens, and dots only (e.g., home.lan)."
    return None


# -----------------------------------------------------------------------------
# Post-boot wiring & live status (OS-agnostic Nginx Proxy Manager + TS + RustDesk)
# -----------------------------------------------------------------------------
def _npm_get_token(npm_url: str, email: str, password: str) -> str:
    req = urllib.request.Request(
        f"{npm_url}/api/tokens",
        data=json.dumps({"identity": email, "secret": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8")).get("token", "")


def _rotate_npm_default_credentials(npm_url: str, default_token: str, new_email: str, new_password: str) -> bool:
    """Update NPM's default admin@example.com / changeme user to match .env on first boot."""
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {default_token}"}

    # Read current user #1 profile so we preserve required fields
    me_req = urllib.request.Request(f"{npm_url}/api/users/1", headers=headers)
    with urllib.request.urlopen(me_req, timeout=15) as resp:
        user = json.loads(resp.read().decode("utf-8"))

    if new_email.lower() != "admin@example.com":
        update_payload = {
            "name": user.get("name") or "Administrator",
            "nickname": user.get("nickname") or "Admin",
            "email": new_email,
            "roles": user.get("roles") or ["admin"],
            "is_disabled": False,
        }
        put_user = urllib.request.Request(
            f"{npm_url}/api/users/1",
            data=json.dumps(update_payload).encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        with urllib.request.urlopen(put_user, timeout=15) as resp:
            resp.read()

    if new_password != "changeme":
        auth_payload = {
            "type": "password",
            "current": "changeme",
            "secret": new_password,
        }
        put_auth = urllib.request.Request(
            f"{npm_url}/api/users/1/auth",
            data=json.dumps(auth_payload).encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        with urllib.request.urlopen(put_auth, timeout=15) as resp:
            resp.read()

    return True


def generate_password(length: int = 24) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def parse_profiles(raw: str) -> list[str]:
    valid = {app["profile"] for app in OPTIONAL_APPS}
    ordered: list[str] = []
    for item in raw.split(","):
        p = item.strip().lower()
        if p in valid and p not in ordered:
            ordered.append(p)
    return ordered


def ensure_optional_secrets(values: dict[str, str], enabled: list[str]) -> list[str]:
    """Auto-generate secure random secrets for newly enabled optional profiles if still defaults."""
    notes: list[str] = []
    if "immich" in enabled and values.get("IMMICH_DB_PASSWORD", "") in ("", "changeme-immich-db"):
        values["IMMICH_DB_PASSWORD"] = generate_password(24)
        notes.append("Generated random IMMICH_DB_PASSWORD in .env")
    if "paperless" in enabled:
        if values.get("PAPERLESS_SECRET_KEY", "") in ("", "changeme-paperless-secret-key"):
            values["PAPERLESS_SECRET_KEY"] = generate_password(40)
            notes.append("Generated random PAPERLESS_SECRET_KEY in .env")
        if values.get("PAPERLESS_ADMIN_PASSWORD", "") in ("", "changeme-paperless"):
            pw = generate_password(18)
            values["PAPERLESS_ADMIN_PASSWORD"] = pw
            notes.append(f"Generated Paperless-ngx login -> admin / {pw}")
    if "zigbee" in enabled and not values.get("ZIGBEE_AUTH_TOKEN", "").strip():
        tok = generate_password(24)
        values["ZIGBEE_AUTH_TOKEN"] = tok
        notes.append("Generated random ZIGBEE_AUTH_TOKEN in .env (protects Zigbee2MQTT UI)")
    return notes


def ensure_dozzle_auth(values: dict[str, str]) -> list[str]:
    """Provision bcrypt-hashed data/dozzle/users.yml so Dozzle requires login before LAN exposure."""
    notes: list[str] = []
    dozzle_dir = STACK_DIR / "data" / "dozzle"
    users_file = dozzle_dir / "users.yml"

    if users_file.is_file() and users_file.stat().st_size > 0:
        values["DOZZLE_AUTH_PROVIDER"] = "simple"
        values["DOZZLE_BIND_IP"] = "0.0.0.0"
        return notes

    docker_bin = shutil.which("docker")
    if not docker_bin:
        values["DOZZLE_AUTH_PROVIDER"] = "none"
        values["DOZZLE_BIND_IP"] = "127.0.0.1"
        return notes

    pw = values.get("DOZZLE_PASSWORD", "").strip() or generate_password(18)
    email = sanitize_env_value(values.get("NPM_EMAIL", "admin@home.lan")) or "admin@home.lan"

    try:
        res = subprocess.run(
            [
                docker_bin,
                "run",
                "--rm",
                "amir20/dozzle:latest",
                "generate",
                "admin",
                "--password",
                pw,
                "--email",
                email,
                "--name",
                "Admin",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120,
            check=False,
        )
        if res.returncode == 0 and "users:" in res.stdout:
            dozzle_dir.mkdir(parents=True, exist_ok=True)
            if platform.system() != "Windows":
                try:
                    os.chmod(dozzle_dir, 0o700)
                except OSError:
                    pass
            users_file.write_text(res.stdout, encoding="utf-8")
            if platform.system() != "Windows":
                try:
                    os.chmod(users_file, 0o600)
                except OSError:
                    pass
            values["DOZZLE_PASSWORD"] = pw
            values["DOZZLE_AUTH_PROVIDER"] = "simple"
            values["DOZZLE_BIND_IP"] = "0.0.0.0"
            notes.append("Provisioned Dozzle bcrypt login (data/dozzle/users.yml, chmod 600) -> admin")
            return notes
    except (OSError, subprocess.SubprocessError):
        pass

    # Fail closed: keep Dozzle strictly loopback-only if auth could not be provisioned
    values["DOZZLE_AUTH_PROVIDER"] = "none"
    values["DOZZLE_BIND_IP"] = "127.0.0.1"
    notes.append("Dozzle auth not provisioned yet; kept Dozzle loopback-only (127.0.0.1:8888)")
    return notes


def prompt_optional_profiles(current_profiles: list[str]) -> list[str]:
    selected = set(current_profiles)
    print(
        dim(
            "  Core 17 containers always start automatically. Optional apps below start ONLY\n"
            "  if enabled here (0 MB RAM when OFF). Once enabled, you can also stop/start\n"
            "  any container with one click in Portainer."
        )
    )
    while True:
        print("")
        for idx, app in enumerate(OPTIONAL_APPS, start=1):
            is_on = app["profile"] in selected
            status = green("[ON] ") if is_on else dim("[OFF]")
            tag = yellow(" (heavy)") if app["ram"] == "heavy" else ""
            print(f"  {bold(str(idx))}. {status} {bold(app['name'])}{tag} — {dim(app['desc'])}")

        print(dim("\n  Enter numbers to toggle (e.g. '1 2 4'), 'all', 'none', or press Enter to continue."))
        raw = input(f"  {bold('Toggle optional apps')}: ").strip().lower()
        if not raw:
            break
        if raw == "all":
            selected = {app["profile"] for app in OPTIONAL_APPS}
            continue
        if raw == "none":
            selected.clear()
            continue

        tokens = re.split(r"[\s,]+", raw)
        invalid = []
        for tok in tokens:
            if tok.isdigit() and 1 <= int(tok) <= len(OPTIONAL_APPS):
                prof = OPTIONAL_APPS[int(tok) - 1]["profile"]
                if prof in selected:
                    selected.remove(prof)
                else:
                    selected.add(prof)
            elif tok in {app["profile"] for app in OPTIONAL_APPS}:
                if tok in selected:
                    selected.remove(tok)
                else:
                    selected.add(tok)
            else:
                invalid.append(tok)
        if invalid:
            print(yellow(f"  Ignored unrecognized entries: {', '.join(invalid)}"))

    ordered = [app["profile"] for app in OPTIONAL_APPS if app["profile"] in selected]
    if {"immich", "frigate"}.issubset(selected):
        print(
            yellow(
                "  Heads up: Running both Immich (ML) and Frigate (AI NVR) together can push an 8 GB RAM NUC.\n"
                "            Consider 16 GB RAM, or stop one in Portainer when not needed."
            )
        )
    return ordered


def wire_nginx_proxy_manager(
    npm_url: str,
    email: str,
    password: str,
    domain: str,
    enabled_profiles: list[str] | None = None,
    ha_upstream_host: str = "homeassistant",
) -> bool:
    print(f"\n==> Waiting for Nginx Proxy Manager API ({npm_url}) to come online...")
    ready = False
    for _ in range(45):
        try:
            with urllib.request.urlopen(f"{npm_url}/api/", timeout=5) as resp:
                if resp.status < 500:
                    ready = True
                    break
        except Exception:
            time.sleep(2)

    if not ready:
        print(red(f"  ERROR: Nginx Proxy Manager did not respond at {npm_url} within 90s."))
        print("         Check logs with: docker compose logs nginx-proxy-manager")
        return False

    print(green("  Nginx Proxy Manager is online."))
    print(f"==> Authenticating with Nginx Proxy Manager ({email})...")

    token = ""
    try:
        token = _npm_get_token(npm_url, email, password)
    except urllib.error.HTTPError as exc:
        if exc.code == 401 and (email.lower() != "admin@example.com" or password != "changeme"):
            # Fresh first-boot NPM still has default creds — auto-rotate them to match .env!
            print(yellow("  First-boot default login detected — rotating NPM admin credentials to match .env..."))
            try:
                default_token = _npm_get_token(npm_url, "admin@example.com", "changeme")
                if default_token:
                    _rotate_npm_default_credentials(npm_url, default_token, email, password)
                    token = _npm_get_token(npm_url, email, password)
                    print(green(f"  Rotated Nginx Proxy Manager admin login to {email}!"))
            except Exception as rot_exc:
                print(red(f"  ERROR: Automatic NPM credential rotation failed: {rot_exc}"))
                print("         Verify NPM_EMAIL / NPM_PASSWORD in .env, then run: python3 setup.py --connect-only")
                return False
        else:
            body = exc.read().decode("utf-8", "ignore")
            print(red(f"  ERROR: NPM auth failed (HTTP {exc.code}): {body}"))
            print("         Verify NPM_EMAIL / NPM_PASSWORD in .env, then run: python3 setup.py --connect-only")
            return False
    except Exception as exc:
        print(red(f"  ERROR: Could not reach NPM auth endpoint: {exc}"))
        return False

    if not token:
        print(red("  ERROR: Empty NPM API token returned."))
        return False

    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    req = urllib.request.Request(f"{npm_url}/api/nginx/proxy-hosts", headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        existing_hosts = json.loads(resp.read().decode("utf-8"))

    existing_by_domain: dict[str, dict] = {}
    for host in existing_hosts:
        for d in host.get("domain_names", []):
            existing_by_domain[d.lower()] = host

    ha_fwd_host = (ha_upstream_host or "homeassistant").strip() or "homeassistant"
    routes = [
        (f"home.{domain}", "http", "homepage", 3000),
        (f"ha.{domain}", "http", ha_fwd_host, 8123),
        (f"jellyfin.{domain}", "http", "jellyfin", 8096),
        (f"iptv.{domain}", "http", "iptv", 8080),
        (f"pihole.{domain}", "http", "pihole", 80),
        (f"uptime.{domain}", "http", "uptime-kuma", 3001),
        (f"portainer.{domain}", "http", "portainer", 9000),
        (f"proxy.{domain}", "http", "nginx-proxy-manager", 81),
        (f"metrics.{domain}", "http", "beszel", 8090),
        (f"logs.{domain}", "http", "dozzle", 8080),
        (f"files.{domain}", "http", "filebrowser", 80),
        (f"pdf.{domain}", "http", "stirling-pdf", 8080),
    ]
    enabled_set = set(enabled_profiles or [])
    for app in OPTIONAL_APPS:
        if app["profile"] in enabled_set:
            sub, scheme, fwd_host, fwd_port = app["proxy"]
            routes.append((f"{sub}.{domain}", scheme, fwd_host, fwd_port))

    print(f"==> Wiring reverse proxy hosts for *.{domain} (WebSockets enabled)...")
    for fqdn, scheme, forward_host, forward_port in routes:
        existing_host = existing_by_domain.get(fqdn.lower())
        if existing_host is not None:
            cur_host = str(existing_host.get("forward_host", ""))
            cur_port = int(existing_host.get("forward_port", 0) or 0)
            if cur_host == forward_host and cur_port == forward_port:
                print(dim(f"    [skip]  {fqdn} -> {scheme}://{forward_host}:{forward_port} (already exists)"))
                continue
            host_id = existing_host.get("id")
            if host_id:
                update_payload = {
                    "domain_names": existing_host.get("domain_names", [fqdn]),
                    "forward_scheme": scheme,
                    "forward_host": forward_host,
                    "forward_port": forward_port,
                    "access_list_id": existing_host.get("access_list_id", 0),
                    "certificate_id": existing_host.get("certificate_id", 0),
                    "caching_enabled": bool(existing_host.get("caching_enabled", False)),
                    "block_exploits": bool(existing_host.get("block_exploits", True)),
                    "allow_websocket_upgrade": bool(existing_host.get("allow_websocket_upgrade", True)),
                    "http2_support": bool(existing_host.get("http2_support", False)),
                    "ssl_forced": bool(existing_host.get("ssl_forced", False)),
                    "hsts_enabled": bool(existing_host.get("hsts_enabled", False)),
                    "hsts_subdomains": bool(existing_host.get("hsts_subdomains", False)),
                    "advanced_config": existing_host.get("advanced_config", ""),
                    "locations": existing_host.get("locations", []),
                    "meta": existing_host.get("meta", {"letsencrypt_agree": False, "dns_challenge": False}),
                    "enabled": bool(existing_host.get("enabled", True)),
                }
                put = urllib.request.Request(
                    f"{npm_url}/api/nginx/proxy-hosts/{host_id}",
                    data=json.dumps(update_payload).encode("utf-8"),
                    headers=headers,
                    method="PUT",
                )
                try:
                    with urllib.request.urlopen(put, timeout=15) as resp:
                        resp.read()
                    print(
                        green(
                            f"    [updated] {fqdn}: {cur_host}:{cur_port} -> {scheme}://{forward_host}:{forward_port}"
                        )
                    )
                except urllib.error.HTTPError as exc:
                    print(red(f"    [error] update {fqdn}: HTTP {exc.code} - {exc.read().decode('utf-8', 'ignore')}"))
            continue
        payload = {
            "domain_names": [fqdn],
            "forward_scheme": scheme,
            "forward_host": forward_host,
            "forward_port": forward_port,
            "access_list_id": 0,
            "certificate_id": 0,
            "caching_enabled": False,
            "block_exploits": True,
            "allow_websocket_upgrade": True,
            "http2_support": False,
            "ssl_forced": False,
            "hsts_enabled": False,
            "hsts_subdomains": False,
            "advanced_config": "",
            "locations": [],
            "meta": {"letsencrypt_agree": False, "dns_challenge": False},
        }
        post = urllib.request.Request(
            f"{npm_url}/api/nginx/proxy-hosts",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(post, timeout=15) as resp:
                resp.read()
            print(green(f"    [added] {fqdn} -> {scheme}://{forward_host}:{forward_port}"))
        except urllib.error.HTTPError as exc:
            print(red(f"    [error] {fqdn}: HTTP {exc.code} - {exc.read().decode('utf-8', 'ignore')}"))
    return True


def read_rustdesk_pubkey(wait_seconds: int = 8) -> str:
    for _ in range(wait_seconds):
        if RUSTDESK_PUBKEY_FILE.is_file() and RUSTDESK_PUBKEY_FILE.stat().st_size > 0:
            return RUSTDESK_PUBKEY_FILE.read_text(encoding="utf-8", errors="ignore").strip()
        time.sleep(1)
    return ""


def get_tailscale_status() -> tuple[str, str]:
    """Return (tailscale_ipv4, login_url_if_any)."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return "", ""
    try:
        res = subprocess.run(
            [docker_bin, "exec", "tailscale", "tailscale", "ip", "-4"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=6,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0].strip(), ""
    except (OSError, subprocess.SubprocessError):
        pass

    # If not logged in yet, see if an interactive auth URL appeared in logs
    try:
        logs = subprocess.run(
            [docker_bin, "logs", "--tail", "40", "tailscale"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=6,
            check=False,
        )
        match = re.findall(r"https://login\.tailscale\.com/a/[A-Za-z0-9_-]+", logs.stdout or "")
        if match:
            return "", match[-1]
    except (OSError, subprocess.SubprocessError):
        pass
    return "", ""


def get_filebrowser_initial_password() -> str:
    """Extract FileBrowser's auto-generated first-boot admin password from container logs if present."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return ""
    try:
        logs = subprocess.run(
            [docker_bin, "logs", "--tail", "40", "filebrowser"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=6,
            check=False,
        )
        match = re.findall(r"randomly generated password:\s*(\S+)", logs.stdout or "", flags=re.IGNORECASE)
        if match:
            return match[-1].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def print_connection_summary(env: dict[str, str]) -> None:
    host_ip = env.get("HOST_IP") or "127.0.0.1"
    domain = env.get("LOCAL_DOMAIN") or "home.lan"
    ts_routes = env.get("TS_ROUTES") or DOCKER_SUBNET
    ts_extra = env.get("TS_EXTRA_ARGS") or ""
    rd_relay = env.get("RUSTDESK_RELAY_HOST") or host_ip

    rd_key = read_rustdesk_pubkey(wait_seconds=6)
    ts_ip, ts_login_url = get_tailscale_status()
    fb_pw = get_filebrowser_initial_password()

    banner("Smart Home Box — Connected & Ready!")

    print(bold("\nDirect URLs (work immediately):"))
    print(f"  Homepage Dashboard  : http://{host_ip}:3000")
    print(f"  Home Assistant      : http://{host_ip}:8123")
    print(f"  Jellyfin            : http://{host_ip}:8096")
    print(f"  Rebel IPTV          : http://{host_ip}:8080")
    print(f"  FileBrowser         : http://{host_ip}:8085")
    print(f"  Stirling-PDF        : http://{host_ip}:8086")
    print(f"  Beszel Metrics      : http://{host_ip}:8090")
    print(f"  Dozzle Logs         : http://{host_ip}:8888")
    print(f"  Portainer           : https://{host_ip}:9443")
    print(f"  Nginx Proxy Manager : http://{host_ip}:81")
    print(f"  Uptime Kuma         : http://{host_ip}:3001")
    print(f"  Pi-hole Admin       : http://{host_ip}:8053/admin")

    print(bold(f"\nReverse-Proxy URLs (with Pi-hole DNS at {host_ip} or {PIHOLE_STATIC_IP}):"))
    print(f"  Homepage            : http://home.{domain}")
    print(f"  Home Assistant      : http://ha.{domain}")
    print(f"  Jellyfin            : http://jellyfin.{domain}")
    print(f"  Rebel IPTV          : http://iptv.{domain}")
    print(f"  FileBrowser         : http://files.{domain}")
    print(f"  Stirling-PDF        : http://pdf.{domain}")
    print(f"  Beszel Metrics      : http://metrics.{domain}")
    print(f"  Dozzle Logs         : http://logs.{domain}")
    print(f"  Portainer           : http://portainer.{domain}")
    print(f"  Nginx Proxy Manager : http://proxy.{domain}")
    print(f"  Uptime Kuma         : http://uptime.{domain}")
    print(f"  Pi-hole Admin       : http://pihole.{domain}/admin")

    print(bold("\nTailscale (Mesh VPN & Subnet Router):"))
    if ts_ip:
        print(f"  Tailscale IPv4      : {green(ts_ip)}")
    elif ts_login_url:
        print(f"  Login Required      : {yellow(ts_login_url)}")
    else:
        print(f"  Status              : {yellow('Not authenticated yet — run: docker logs tailscale')}")
    print(f"  Advertised Routes   : {ts_routes}")
    if "--advertise-exit-node" in ts_extra:
        print("  Exit Node           : Advertised (approve in Tailscale Admin Console)")
    print("  Next Step           : Approve routes at https://login.tailscale.com/admin/machines")
    print(f"  Pi-hole Split DNS   : Point Tailscale DNS to {host_ip} (or {PIHOLE_STATIC_IP})")

    print(bold("\nRustDesk Server (Private Encrypted-Only — LAN & Tailscale):"))
    print(f"  ID / Relay Server   : {rd_relay}  (or rustdesk.{domain} / {RUSTDESK_HBBS_STATIC_IP})")
    if rd_key:
        print(f"  Public Key          : {green(rd_key)}")
    else:
        print(f"  Public Key          : {yellow('Pending — check data/rustdesk/id_ed25519.pub')}")

    if fb_pw:
        print(bold("\nFileBrowser First-Boot Login:"))
        print(f"  Username / Password : admin / {green(fb_pw)}  (change in FileBrowser -> Settings)")

    if env.get("DOZZLE_AUTH_PROVIDER") == "simple" and env.get("DOZZLE_PASSWORD"):
        print(bold("\nDozzle Log Viewer Login (bcrypt auth enabled):"))
        print(f"  Username / Password : admin / {green(env['DOZZLE_PASSWORD'])}  (stored in data/dozzle/users.yml)")
    elif env.get("DOZZLE_AUTH_PROVIDER", "none") != "simple":
        print(bold("\nDozzle Log Viewer:"))
        print("  Access              : Loopback-only (127.0.0.1:8888) until auth is enabled")

    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    if "zigbee" in enabled_profiles and env.get("ZIGBEE_AUTH_TOKEN"):
        print(bold("\nZigbee2MQTT Frontend Auth Token:"))
        print(f"  Token               : {green(env['ZIGBEE_AUTH_TOKEN'])}")
    if enabled_profiles:
        print(bold("\nEnabled Optional Add-On Apps:"))
        for app in OPTIONAL_APPS:
            if app["profile"] in enabled_profiles:
                direct = app["direct_url"].format(host_ip=host_ip)
                sub = app["proxy"][0]
                print(f"  {app['name']:<23}: {direct:<28} (or http://{sub}.{domain})")
        print(dim("  Toggle optional auto-start apps anytime: python3 setup.py --apps (or stop/start in Portainer)"))
    else:
        print(bold("\nOptional Add-On Apps:"))
        print("  None enabled yet (0 MB RAM used). Enable anytime with: python3 setup.py --apps")

    ha_mode = env.get("HA_NETWORK_MODE", "bridge")
    ha_upstream = env.get("HA_UPSTREAM_HOST", "host.docker.internal" if ha_mode == "host" else "homeassistant")
    print(bold("\nHome Assistant Networking:"))
    if ha_mode == "host":
        print(f"  Mode                : {green('Host Networking (network_mode: host)')} — full LAN mDNS/SSDP/Matter/HomeKit discovery")
        print(f"  Companion Services  : Connect HA to MQTT/Frigate/Jellyfin via 127.0.0.1:<port> (e.g., 127.0.0.1:1883)")
    else:
        print(f"  Mode                : {yellow('Docker Bridge (smarthome)')} — add LAN devices by IP, or use Host mode on Linux")

    print(bold("\nFinal 2-Minute In-App Setup:"))
    print("  1. Jellyfin -> Live TV -> HDHomeRun: http://iptv:8080 | XMLTV: http://iptv:8080/epg.xml")
    print("  2. Beszel (:8090) -> Add System -> Host/IP: /beszel_socket/beszel.sock")
    print("     (paste generated KEY & TOKEN into .env and run `docker compose up -d`)")
    print(
        f"  3. Uptime Kuma (:3001) -> Add HTTP monitors (Home Assistant: http://{ha_upstream}:8123) "
        "+ TCP monitors for rustdesk-hbbs:21116 & rustdesk-hbbr:21117"
    )
    print(f"  4. User Guide (LAN & Tailscale) -> http://{host_ip}:8123/local/user-guide.html (or http://ha.{domain}/local/user-guide.html)")
    print(f"     Technical Reference          -> http://{host_ip}:8123/local/technical-guide.html (or {STACK_DIR / 'technical-guide.html'})")
    print(f"     Local offline user guide     -> {STACK_DIR / 'user-guide.html'}")
    print("")


# -----------------------------------------------------------------------------
# Main interactive wizard
# -----------------------------------------------------------------------------
def run_wizard(configure_only: bool = False) -> int:
    os_name = platform.system()
    total_steps = 7 if configure_only else 8

    banner("Smart Home Box — Guided Setup Wizard")
    print(f"  Workspace : {STACK_DIR}")
    print(f"  Host OS   : {os_name} ({platform.machine()}) | Python {platform.python_version()}")

    # Load existing .env if present, falling back to .env.example
    existing = parse_env_file(ENV_EXAMPLE)
    existing_env_only = parse_env_file(ENV_FILE)
    existing.update(existing_env_only)

    # -------------------------------------------------------------------------
    # Step 1: Preflight checks
    # -------------------------------------------------------------------------
    section(1, total_steps, "System & Docker Preflight Check")
    compose_cmd = detect_compose_cmd()
    daemon_ok, daemon_msg = check_docker_daemon()

    if compose_cmd:
        print(f"  {green('[ok]')}   Docker Compose : {' '.join(compose_cmd)}")
    else:
        print(f"  {yellow('[warn]')} Docker Compose : Not found (install Docker Desktop or docker-compose-plugin)")

    if daemon_ok:
        print(f"  {green('[ok]')}   Docker Daemon  : {daemon_msg}")
    else:
        print(f"  {yellow('[warn]')} Docker Daemon  : {daemon_msg}")
        if os_name in ("Darwin", "Windows"):
            print(dim("         Start Docker Desktop before launching the stack."))
        else:
            print(dim("         Start Docker with: sudo systemctl start docker"))

    if check_port_53_linux():
        print(
            f"  {yellow('[warn]')} Port 53        : systemd-resolved stub listener detected on Linux."
        )
        print(
            dim(
                "         Pi-hole needs port 53. If startup fails, set DNSStubListener=no in\n"
                "         /etc/systemd/resolved.conf and restart systemd-resolved."
            )
        )

    # -------------------------------------------------------------------------
    # Step 2: Core Networking & Paths
    # -------------------------------------------------------------------------
    section(2, total_steps, "Core Network, Timezone & Media Path")
    detected_tz = existing.get("TZ") or detect_timezone()
    tz = prompt_text(
        "Timezone (IANA format)",
        default=detected_tz,
        hint="Example: America/Chicago, America/New_York, Europe/London",
    )

    detected_ip = detect_lan_ip()
    current_ip = existing.get("HOST_IP", "127.0.0.1")
    suggested_ip = current_ip if (current_ip and current_ip != "127.0.0.1") else (detected_ip or "127.0.0.1")
    ip_hint = (
        f"Detected LAN IP: {detected_ip}. Use your static LAN IP for home + Tailscale access, "
        "or 127.0.0.1 for local-only testing."
        if detected_ip
        else "Use your box's static LAN IP (e.g. 192.168.1.50) or 127.0.0.1 for local testing."
    )
    host_ip = prompt_text(
        "Smart Home Box IPv4 (HOST_IP)",
        default=suggested_ip,
        hint=ip_hint,
        validator=validate_ipv4,
    )

    local_domain = prompt_text(
        "Local domain suffix (LOCAL_DOMAIN)",
        default=existing.get("LOCAL_DOMAIN", "home.lan"),
        hint="Used by Pi-hole & Nginx Proxy Manager (creates home.<domain>, ha.<domain>, rustdesk.<domain>, etc.)",
        validator=validate_domain,
    )

    media_path = prompt_text(
        "Jellyfin media folder (MEDIA_PATH)",
        default=existing.get("MEDIA_PATH", "./media"),
        hint="Relative (./media) or absolute path (/mnt/media, /Volumes/Media, D:\\Media)",
    )
    resolved_media = Path(media_path)
    if not resolved_media.is_absolute():
        resolved_media = STACK_DIR / resolved_media
    if not resolved_media.exists():
        if prompt_yes_no(f"Create missing media directory '{resolved_media}' now?", default=True):
            resolved_media.mkdir(parents=True, exist_ok=True)
            print(green(f"  Created {resolved_media}"))

    current_ha_mode = existing_env_only.get("HA_NETWORK_MODE") or default_ha_network_mode()
    ha_host_default = current_ha_mode.lower() == "host"
    ha_net_hint = (
        "Recommended on Linux: lets Home Assistant auto-discover LAN smart devices "
        "(mDNS, SSDP/UPnP, Matter, HomeKit, Sonos, Cast, Hue, Shelly, ESPHome). "
        "Nginx Proxy Manager & Homepage are auto-wired via host.docker.internal:8123."
        if os_name == "Linux"
        else "Bridge mode is recommended on macOS/Windows Docker Desktop (Docker runs in a NAT VM, "
        "so host mode cannot see physical LAN multicast). Enable this when deploying on Linux."
    )
    want_ha_host = prompt_yes_no(
        "Enable Home Assistant Host Networking (network_mode: host) for LAN device discovery?",
        default=ha_host_default,
        hint=ha_net_hint,
    )
    ha_net_env = resolve_ha_network_env("host" if want_ha_host else "bridge")

    # -------------------------------------------------------------------------
    # Step 3: Service Credentials
    # -------------------------------------------------------------------------
    section(3, total_steps, "Pi-hole & Nginx Proxy Manager Credentials")
    default_pihole_pw = existing.get("PIHOLE_PASSWORD", "changeme-pihole-password")
    pihole_hint = (
        "Currently set to the insecure default! Enter a strong password or type 'gen' to generate one."
        if default_pihole_pw == "changeme-pihole-password"
        else "Used for Pi-hole Web UI (:8053/admin) and the live Homepage Pi-hole widget."
    )
    pihole_pw = prompt_secret(
        "Pi-hole admin password (PIHOLE_PASSWORD)",
        default=default_pihole_pw,
        hint=pihole_hint,
        offer_generate=True,
    )

    npm_email = prompt_text(
        "Nginx Proxy Manager admin email (NPM_EMAIL)",
        default=existing.get("NPM_EMAIL", "admin@example.com"),
        hint="Pick your real email — setup.py automatically rotates NPM's default login on first boot!",
    )
    default_npm_pw = existing.get("NPM_PASSWORD", "changeme")
    npm_hint = (
        "Currently 'changeme' — enter a strong password (or type 'gen') and setup.py will auto-rotate NPM on first boot!"
        if default_npm_pw == "changeme"
        else "Used for Nginx Proxy Manager (:81), auto-wiring, and the live Homepage NPM widget."
    )
    npm_pw = prompt_secret(
        "Nginx Proxy Manager admin password (NPM_PASSWORD)",
        default=default_npm_pw,
        hint=npm_hint,
        offer_generate=True,
    )

    # -------------------------------------------------------------------------
    # Step 4: Tailscale Remote Access
    # -------------------------------------------------------------------------
    section(4, total_steps, "Tailscale Mesh VPN & Subnet Router")
    ts_hostname = prompt_text(
        "Tailscale device name (TS_HOSTNAME)",
        default=existing.get("TS_HOSTNAME", "smart-home-box"),
        hint="Device name shown in your Tailscale Admin Console.",
    )

    ts_authkey = prompt_secret(
        "Tailscale Auth Key (TS_AUTHKEY)",
        default=existing.get("TS_AUTHKEY", ""),
        hint=(
            "Create a reusable key at https://login.tailscale.com/admin/settings/keys\n"
            "  Or leave blank to sign in via an interactive browser link after startup."
        ),
        allow_empty=True,
    )

    lan_cidr = derive_lan_cidr(host_ip)
    existing_routes = existing.get("TS_ROUTES", DOCKER_SUBNET)
    if lan_cidr and existing_routes == DOCKER_SUBNET:
        suggested_routes = f"{DOCKER_SUBNET},{lan_cidr}"
    else:
        suggested_routes = existing_routes or DOCKER_SUBNET

    ts_routes = prompt_text(
        "Subnets to advertise over Tailscale (TS_ROUTES)",
        default=suggested_routes,
        hint=(
            f"Include {DOCKER_SUBNET} (Docker stack) + your home LAN CIDR (e.g. {lan_cidr or '192.168.1.0/24'}) "
            "so HOST_IP, Pi-hole, and LAN devices work remotely."
        ),
        validator=validate_routes,
    )

    current_extra = existing.get("TS_EXTRA_ARGS", "")
    exit_node_default = "--advertise-exit-node" in current_extra
    want_exit_node = prompt_yes_no(
        "Advertise this box as a Tailscale Exit Node?",
        default=exit_node_default,
        hint="Optional: lets remote devices route all internet traffic through your home network.",
    )
    extra_tokens = [t for t in current_extra.split() if t != "--advertise-exit-node"]
    if want_exit_node:
        extra_tokens.append("--advertise-exit-node")
    ts_extra_args = " ".join(extra_tokens)

    # -------------------------------------------------------------------------
    # Step 5: RustDesk Private Server
    # -------------------------------------------------------------------------
    section(5, total_steps, "RustDesk Private Server (hbbs + hbbr)")
    print(dim("  Runs in strict encrypted-only mode (-k _) over LAN & Tailscale with zero port forwarding."))
    rd_relay_host = prompt_text(
        "RustDesk relay host (RUSTDESK_RELAY_HOST)",
        default=existing.get("RUSTDESK_RELAY_HOST", ""),
        hint=f"Leave blank to automatically use HOST_IP ({host_ip}), or enter rustdesk.{local_domain}.",
        allow_empty=True,
    )

    # -------------------------------------------------------------------------
    # Step 6: Optional Add-On Apps (Docker Compose Profiles)
    # -------------------------------------------------------------------------
    section(6, total_steps, "Optional Add-On Apps (Auto-Start Selection)")
    current_profiles = parse_profiles(existing.get("COMPOSE_PROFILES", ""))
    chosen_profiles = prompt_optional_profiles(current_profiles)

    # -------------------------------------------------------------------------
    # Step 7: Review & Write .env
    # -------------------------------------------------------------------------
    section(7, total_steps, "Review & Save Configuration")
    new_values = dict(existing)
    new_values.update(
        {
            "TZ": tz,
            "HOST_IP": host_ip,
            "LOCAL_DOMAIN": local_domain,
            **ha_net_env,
            "PIHOLE_PASSWORD": pihole_pw,
            "PIHOLE_UPSTREAM_DNS": existing.get("PIHOLE_UPSTREAM_DNS", "1.1.1.1;9.9.9.9"),
            "PIHOLE_DNSSEC": existing.get("PIHOLE_DNSSEC", "true"),
            "NPM_EMAIL": npm_email,
            "NPM_PASSWORD": npm_pw,
            "MEDIA_PATH": media_path,
            "HOMEPAGE_ALLOWED_HOSTS": existing.get("HOMEPAGE_ALLOWED_HOSTS", "*"),
            "TS_HOSTNAME": ts_hostname,
            "TS_AUTHKEY": ts_authkey,
            "TS_ROUTES": ts_routes,
            "TS_EXTRA_ARGS": ts_extra_args,
            "RUSTDESK_RELAY_HOST": rd_relay_host,
            "COMPOSE_PROFILES": ",".join(chosen_profiles),
        }
    )
    secret_notes = ensure_optional_secrets(new_values, chosen_profiles)
    for note in secret_notes:
        print(green(f"  [auto] {note}"))

    print(f"  Timezone            : {new_values['TZ']}")
    print(f"  Host IP             : {new_values['HOST_IP']}")
    print(f"  Local Domain        : *.{new_values['LOCAL_DOMAIN']}")
    print(f"  Home Assistant Net  : {new_values['HA_NETWORK_MODE']} (NPM upstream: {new_values['HA_UPSTREAM_HOST']}:8123)")
    print(f"  Media Path          : {new_values['MEDIA_PATH']}")
    print(f"  Pi-hole Password    : {mask_secret(new_values['PIHOLE_PASSWORD'])}")
    print(f"  NPM Login           : {new_values['NPM_EMAIL']} / {mask_secret(new_values['NPM_PASSWORD'])}")
    print(f"  Tailscale Hostname  : {new_values['TS_HOSTNAME']}")
    print(f"  Tailscale Auth Key  : {mask_secret(new_values['TS_AUTHKEY']) if new_values['TS_AUTHKEY'] else '(interactive login)'}")
    print(f"  Tailscale Routes    : {new_values['TS_ROUTES']}")
    print(f"  Tailscale Exit Node : {'Enabled' if want_exit_node else 'Disabled'}")
    print(f"  RustDesk Relay Host : {new_values['RUSTDESK_RELAY_HOST'] or f'{host_ip} (via HOST_IP)'}")
    print(f"  Optional Apps       : {', '.join(chosen_profiles) if chosen_profiles else '(none — core 17 containers only)'}")
    print("")

    if not prompt_yes_no(f"Write configuration to {ENV_FILE.name}?", default=True):
        print(yellow("  Aborted without modifying .env."))
        return 0

    write_env_file(ENV_FILE, new_values)
    print(green(f"  Saved {ENV_FILE}"))

    if configure_only:
        print(f"\nNext step: run {bold('python3 setup.py --connect-only')} after starting Docker, or run {bold('python3 setup.py')}.")
        return 0

    # -------------------------------------------------------------------------
    # Step 8: Launch & Wire Stack
    # -------------------------------------------------------------------------
    section(8, total_steps, "Launch Containers & Auto-Wire Stack")
    if not compose_cmd or not daemon_ok:
        print(yellow("  Docker is not ready right now — skipping container launch."))
        print("  Once Docker is running, launch & wire everything with:")
        print(f"    {bold('python3 setup.py --connect-only')}  (after `docker compose up -d`)")
        print(f"    or re-run {bold('python3 setup.py')}")
        return 0

    profile_note = f" + {len(chosen_profiles)} optional profile(s)" if chosen_profiles else ""
    if not prompt_yes_no(f"Pull images, start 18 core containers{profile_note}, and auto-wire Nginx Proxy Manager now?", default=True):
        print("\nRun `./start.sh` (macOS/Linux), `.\\start.ps1` (Windows), or `python3 setup.py` whenever you're ready.")
        return 0

    for note in ensure_dozzle_auth(new_values):
        print(green(f"  [sec]  {note}"))
    write_env_file(ENV_FILE, new_values)

    print(f"\n==> Running `{' '.join(compose_cmd)} up -d --remove-orphans`...")
    res = subprocess.run([*compose_cmd, "up", "-d", "--remove-orphans"], cwd=str(STACK_DIR), check=False)
    if res.returncode != 0:
        print(red("  ERROR: `docker compose up -d` exited with an error. Review output above."))
        return res.returncode

    wire_nginx_proxy_manager(
        npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
        email=new_values["NPM_EMAIL"],
        password=new_values["NPM_PASSWORD"],
        domain=new_values["LOCAL_DOMAIN"],
        enabled_profiles=chosen_profiles,
        ha_upstream_host=new_values["HA_UPSTREAM_HOST"],
    )
    print_connection_summary(new_values)
    return 0


def run_backup() -> int:
    """Create a timestamped tar.gz backup of .env, compose config, and ./data (excluding Jellyfin cache)."""
    backups_dir = STACK_DIR / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    if platform.system() != "Windows":
        try:
            os.chmod(backups_dir, 0o700)
        except OSError:
            pass
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archive_path = backups_dir / f"smart-home-backup-{stamp}.tar.gz"

    exclude_parts = {
        ("data", "jellyfin", "cache"),
    }

    def _filter(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(tarinfo.name).parts
        for excl in exclude_parts:
            if parts[: len(excl)] == excl:
                return None
        return tarinfo

    items = [
        p
        for p in (ENV_FILE, STACK_DIR / "docker-compose.yml", HA_HOST_COMPOSE_FILE, STACK_DIR / "data")
        if p.exists()
    ]
    print(f"==> Creating backup archive: {archive_path}")
    with tarfile.open(archive_path, "w:gz") as tar:
        for item in items:
            tar.add(item, arcname=item.relative_to(STACK_DIR).as_posix(), filter=_filter)
    if platform.system() != "Windows":
        try:
            os.chmod(archive_path, 0o600)
        except OSError:
            pass

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    print(green(f"  Backup complete ({size_mb:.2f} MB, chmod 600): {archive_path}"))
    print(dim("  Note: Contains .env secrets & private keys — store offline/encrypted."))
    return 0


def run_apps_manager() -> int:
    """Quick interactive manager to toggle optional add-on apps (COMPOSE_PROFILES) on/off."""
    banner("Smart Home Box — Optional Add-On App Manager")
    env = parse_env_file(ENV_EXAMPLE)
    env.update(parse_env_file(ENV_FILE))

    current_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    chosen_profiles = prompt_optional_profiles(current_profiles)

    env["COMPOSE_PROFILES"] = ",".join(chosen_profiles)
    for note in ensure_optional_secrets(env, chosen_profiles):
        print(green(f"  [auto] {note}"))

    print(f"\n  Enabled optional apps: {', '.join(chosen_profiles) if chosen_profiles else '(none — core 17 containers only)'}")
    if not prompt_yes_no(f"Save COMPOSE_PROFILES to {ENV_FILE.name}?", default=True):
        print(yellow("  No changes saved."))
        return 0

    write_env_file(ENV_FILE, env)
    print(green(f"  Updated {ENV_FILE}"))

    compose_cmd = detect_compose_cmd()
    daemon_ok, _ = check_docker_daemon()
    if compose_cmd and daemon_ok:
        if prompt_yes_no("Apply changes now (`docker compose up -d --remove-orphans` + wire proxies)?", default=True):
            res = subprocess.run([*compose_cmd, "up", "-d", "--remove-orphans"], cwd=str(STACK_DIR), check=False)
            if res.returncode != 0:
                print(red("  ERROR: `docker compose up -d --remove-orphans` exited with an error."))
                return res.returncode
            wire_nginx_proxy_manager(
                npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
                email=env.get("NPM_EMAIL", "admin@example.com"),
                password=env.get("NPM_PASSWORD", "changeme"),
                domain=env.get("LOCAL_DOMAIN", "home.lan"),
                enabled_profiles=chosen_profiles,
                ha_upstream_host=env.get("HA_UPSTREAM_HOST", "homeassistant"),
            )
            print_connection_summary(env)
    else:
        print(yellow("  Docker isn't running right now. Run `./start.sh` or `docker compose up -d --remove-orphans` when ready."))
    return 0


def run_connect_only() -> int:
    env = parse_env_file(ENV_EXAMPLE)
    env.update(parse_env_file(ENV_FILE))
    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    ok = wire_nginx_proxy_manager(
        npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
        email=env.get("NPM_EMAIL", "admin@example.com"),
        password=env.get("NPM_PASSWORD", "changeme"),
        domain=env.get("LOCAL_DOMAIN", "home.lan"),
        enabled_profiles=enabled_profiles,
        ha_upstream_host=env.get("HA_UPSTREAM_HOST", "homeassistant"),
    )
    print_connection_summary(env)
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Smart Home Box — OS-agnostic interactive setup wizard (macOS, Linux, Windows)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--web",
        action="store_true",
        help="Launch the browser-based local Web Setup Wizard (http://127.0.0.1:8765).",
    )
    mode.add_argument(
        "--apps",
        action="store_true",
        help="Toggle optional add-on apps (COMPOSE_PROFILES) on/off and optionally apply immediately.",
    )
    mode.add_argument(
        "--configure-only",
        action="store_true",
        help="Run the interactive .env configuration wizard without starting Docker containers.",
    )
    mode.add_argument(
        "--connect-only",
        action="store_true",
        help="Skip prompts; rotate default NPM creds if needed, wire proxy hosts, and print Tailscale & RustDesk info.",
    )
    mode.add_argument(
        "--backup",
        action="store_true",
        help="Create a timestamped backup archive of .env, docker-compose.yml, and ./data/ in ./backups/.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address for --web mode (default: 127.0.0.1; use 0.0.0.0 only on a trusted LAN).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port for --web mode (default: 8765).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the browser when using --web.",
    )
    args = parser.parse_args()

    try:
        if args.web:
            import setup_web

            return setup_web.run_web_server(host=args.host, port=args.port, open_browser=not args.no_browser)
        if args.apps:
            return run_apps_manager()
        if args.connect_only:
            return run_connect_only()
        if args.backup:
            return run_backup()
        return run_wizard(configure_only=args.configure_only)
    except KeyboardInterrupt:
        print(yellow("\n\nSetup cancelled by user."))
        return 130


if __name__ == "__main__":
    sys.exit(main())
