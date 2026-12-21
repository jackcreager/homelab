#!/usr/bin/env python3
"""
Smart Home Box — OS-Agnostic Interactive Setup Wizard
=====================================================
Works on macOS, Linux, and Windows using only the Python 3 standard library.

Usage:
  python3 setup.py                  # Full terminal wizard (.env + bespoke apps + launch + wire)
  python3 setup.py --web            # Browser-based Web Setup Wizard (http://127.0.0.1:8765)
  python3 setup.py --apps           # Pick/toggle any apps on/off & apply changes
  python3 setup.py --update         # Safe 1-step update (backup -> pull -> recreate -> prune)
  python3 setup.py --configure-only # Only configure .env & apps without launching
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
ZIGBEE_USB_COMPOSE_FILE = STACK_DIR / "docker-compose.zigbee-usb.yml"
IGPU_COMPOSE_FILE = STACK_DIR / "docker-compose.igpu.yml"
RUSTDESK_PUBKEY_FILE = STACK_DIR / "data" / "rustdesk" / "id_ed25519.pub"

DOCKER_SUBNET = "172.30.0.0/24"
PIHOLE_STATIC_IP = "172.30.0.53"
RUSTDESK_HBBS_STATIC_IP = "172.30.0.120"


def has_linux_igpu() -> bool:
    """Return True if running on Linux with a /dev/dri GPU device available."""
    return platform.system() == "Linux" and Path("/dev/dri").exists()


def default_ha_network_mode() -> str:
    """Default to host networking on Linux for full LAN IoT discovery; bridge on macOS/Windows."""
    return "host" if platform.system() == "Linux" else "bridge"


def resolve_ha_network_env(mode: str, enabled_profiles: list[str] | None = None) -> dict[str, str]:
    """Return consistent .env keys for Home Assistant host vs. bridge networking."""
    normalized = "host" if str(mode).strip().lower() == "host" else "bridge"
    ha_selected = enabled_profiles is None or "homeassistant" in enabled_profiles
    if normalized == "host" and ha_selected:
        return {
            "HA_NETWORK_MODE": "host",
            "HA_UPSTREAM_HOST": "host.docker.internal",
            "COMPOSE_PATH_SEPARATOR": ":",
            "COMPOSE_FILE": "docker-compose.yml:docker-compose.ha-host.yml",
        }
    return {
        "HA_NETWORK_MODE": normalized,
        "HA_UPSTREAM_HOST": "host.docker.internal" if normalized == "host" else "homeassistant",
        "COMPOSE_PATH_SEPARATOR": ":",
        "COMPOSE_FILE": "docker-compose.yml",
    }


def resolve_compose_env(values: dict[str, str], enabled_profiles: list[str]) -> None:
    """Assemble COMPOSE_FILE & hardware/serial env keys based ONLY on the user's selected apps."""
    selected = set(enabled_profiles)
    compose_files = ["docker-compose.yml"]

    # 1. Home Assistant host networking override (only if homeassistant is selected + host mode)
    ha_mode = "host" if str(values.get("HA_NETWORK_MODE", "bridge")).strip().lower() == "host" else "bridge"
    values["HA_NETWORK_MODE"] = ha_mode
    values["HA_UPSTREAM_HOST"] = "host.docker.internal" if ha_mode == "host" else "homeassistant"
    if "homeassistant" in selected and ha_mode == "host":
        compose_files.append("docker-compose.ha-host.yml")

    # 2. Zigbee2MQTT USB dongle vs PoE coordinator (only if zigbee is selected)
    zigbee_dev = sanitize_env_value(values.get("ZIGBEE_DEVICE", "/dev/ttyACM0")) or "/dev/ttyACM0"
    values["ZIGBEE_DEVICE"] = zigbee_dev
    if zigbee_dev.startswith("/dev/"):
        values["ZIGBEE_SERIAL_PORT"] = "/dev/ttyACM0"
        if "zigbee" in selected and platform.system() == "Linux":
            compose_files.append("docker-compose.zigbee-usb.yml")
    else:
        # PoE / LAN coordinator (e.g. tcp://192.168.1.50:6638) — no USB device mount needed
        values["ZIGBEE_SERIAL_PORT"] = zigbee_dev

    # 3. Linux Intel QuickSync / AMD VA-API (/dev/dri) override (only if jellyfin or frigate is selected)
    igpu_on = str(values.get("ENABLE_LINUX_IGPU", "false")).strip().lower() in ("true", "1", "yes")
    values["ENABLE_LINUX_IGPU"] = "true" if igpu_on else "false"
    if igpu_on and ({"jellyfin", "frigate"} & selected) and platform.system() == "Linux":
        compose_files.append("docker-compose.igpu.yml")

    values["COMPOSE_PATH_SEPARATOR"] = ":"
    values["COMPOSE_FILE"] = ":".join(compose_files)


STARTER_DATA_SUBDIRS: dict[str, list[str]] = {
    "homeassistant": ["homeassistant"],
    "homepage": ["homepage"],
    "zigbee": ["mosquitto", "zigbee2mqtt"],
    "frigate": ["mosquitto", "frigate"],
}


def normalize_env_path(raw: str, default: str) -> str:
    """Normalize a user-entered folder path for cross-platform .env & Docker Compose use."""
    cleaned = sanitize_env_value(raw).strip()
    if not cleaned:
        return default
    if cleaned.startswith("~"):
        cleaned = str(Path(cleaned).expanduser())
    cleaned = cleaned.replace("\\", "/")
    if len(cleaned) > 1 and cleaned.endswith("/") and not re.fullmatch(r"[A-Za-z]:/", cleaned):
        cleaned = cleaned.rstrip("/")
    return cleaned


def get_data_dir(values: dict[str, str] | None = None) -> Path:
    """Resolve the active Docker data directory (DATA_PATH, default ./data relative to STACK_DIR)."""
    raw = (values or {}).get("DATA_PATH", "./data")
    norm = normalize_env_path(raw, "./data")
    p = Path(norm)
    if not p.is_absolute():
        p = STACK_DIR / p
    return p


def seed_starter_configs(data_dir: Path, enabled_profiles: list[str]) -> list[str]:
    """Copy repo starter configs into a custom DATA_PATH for selected apps without overwriting."""
    notes: list[str] = []
    source_root = (STACK_DIR / "data").resolve()
    try:
        target_root = data_dir.resolve()
    except OSError:
        target_root = data_dir
    if target_root == source_root or not source_root.is_dir():
        return notes

    subdirs: set[str] = set()
    for prof in enabled_profiles:
        for sub in STARTER_DATA_SUBDIRS.get(prof, []):
            subdirs.add(sub)

    copied = 0
    for sub in sorted(subdirs):
        src_sub = source_root / sub
        if not src_sub.is_dir():
            continue
        for src_file in src_sub.rglob("*"):
            if not src_file.is_file():
                continue
            rel = src_file.relative_to(source_root)
            dst_file = data_dir / rel
            if not dst_file.exists():
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
                copied += 1
    if copied:
        notes.append(f"Seeded {copied} starter config file(s) into {data_dir} (existing files preserved)")
    return notes


APP_HOST_PORTS: dict[str, list[int]] = {
    "homeassistant": [8123],
    "zigbee": [8099, 1883],
    "frigate": [5080, 8971, 8554, 8555],
    "scrypted": [10443, 11080],
    "jellyfin": [8096],
    "iptv": [8082],
    "immich": [2283],
    "audiobookshelf": [13378],
    "seerr": [5055],
    "filebrowser": [8085],
    "stirling-pdf": [8086],
    "vaultwarden": [8222],
    "mealie": [9925],
    "paperless": [8010],
    "pihole": [53, 8053],
    "npm": [80, 443, 81],
    "rustdesk": [21115, 21116, 21117],
    "homepage": [3000],
    "portainer": [9443],
    "uptime-kuma": [3001],
    "beszel": [8090],
    "dozzle": [8888],
}

# Host ports that can be cleanly overridden via .env without editing docker-compose.yml
APP_PORT_ENV_OVERRIDES: dict[str, tuple[str, int]] = {
    "homepage": ("HOMEPAGE_PORT", 3000),
    "iptv": ("IPTV_PORT", 8082),
    "dozzle": ("DOZZLE_PORT", 8888),
    "zigbee": ("ZIGBEE_PORT", 8099),
    "frigate": ("FRIGATE_HTTP_PORT", 5080),
}

APP_PRIMARY_CONTAINERS: dict[str, str] = {
    "homeassistant": "homeassistant",
    "zigbee": "zigbee2mqtt",
    "frigate": "frigate",
    "scrypted": "scrypted",
    "jellyfin": "jellyfin",
    "iptv": "rebel-iptv",
    "immich": "immich-server",
    "audiobookshelf": "audiobookshelf",
    "seerr": "seerr",
    "filebrowser": "filebrowser",
    "stirling-pdf": "stirling-pdf",
    "vaultwarden": "vaultwarden",
    "mealie": "mealie",
    "paperless": "paperless",
    "pihole": "pihole",
    "npm": "nginx-proxy-manager",
    "tailscale": "tailscale",
    "rustdesk": "rustdesk-hbbs",
    "homepage": "homepage",
    "portainer": "portainer",
    "uptime-kuma": "uptime-kuma",
    "beszel": "beszel",
    "dozzle": "dozzle",
    "diun": "diun",
}

SHARED_LOGIN_PROFILES: set[str] = {"pihole", "npm", "paperless", "dozzle"}


def apply_install_dir_paths(values: dict[str, str], install_dir: str, unified: bool = True) -> None:
    """Derive DATA_PATH, MEDIA_PATH & IMMICH_UPLOAD_PATH from a single Base Install Folder."""
    norm_base = normalize_env_path(install_dir, ".")
    if norm_base in ("", "./"):
        norm_base = "."
    values["INSTALL_DIR"] = norm_base
    if unified:
        if norm_base == ".":
            values["DATA_PATH"] = "./data"
            values["MEDIA_PATH"] = "./media"
            values["IMMICH_UPLOAD_PATH"] = "./data/immich/library"
        else:
            values["DATA_PATH"] = f"{norm_base}/data"
            values["MEDIA_PATH"] = f"{norm_base}/media"
            values["IMMICH_UPLOAD_PATH"] = f"{norm_base}/photos"


def apply_shared_login_env(values: dict[str, str], enabled_profiles: list[str]) -> list[str]:
    """When USE_SHARED_LOGIN=true, propagate one Universal Local Login to supported selected apps."""
    notes: list[str] = []
    use_shared = str(values.get("USE_SHARED_LOGIN", "true")).strip().lower() in ("true", "1", "yes")
    values["USE_SHARED_LOGIN"] = "true" if use_shared else "false"
    admin_email = sanitize_env_value(values.get("ADMIN_EMAIL", "")) or values.get("NPM_EMAIL") or "admin@home.lan"
    admin_user = sanitize_env_value(values.get("ADMIN_USER", "")) or values.get("PAPERLESS_ADMIN_USER") or "admin"
    admin_pw = sanitize_env_value(values.get("ADMIN_PASSWORD", ""))
    values["ADMIN_EMAIL"] = admin_email
    values["ADMIN_USER"] = admin_user
    values["ADMIN_PASSWORD"] = admin_pw

    if not use_shared:
        return notes

    selected = set(enabled_profiles)
    applied: list[str] = []
    if "npm" in selected:
        values["NPM_EMAIL"] = admin_email
        if admin_pw:
            values["NPM_PASSWORD"] = admin_pw
        applied.append("NPM")
    if "pihole" in selected and admin_pw:
        values["PIHOLE_PASSWORD"] = admin_pw
        applied.append("Pi-hole")
    if "paperless" in selected:
        values["PAPERLESS_ADMIN_USER"] = admin_user
        if admin_pw:
            values["PAPERLESS_ADMIN_PASSWORD"] = admin_pw
        applied.append("Paperless")
    if "dozzle" in selected and admin_pw:
        values["DOZZLE_PASSWORD"] = admin_pw
        applied.append("Dozzle")

    if applied and admin_pw:
        notes.append(f"Applied Universal Local Login to: {', '.join(applied)}")
    return notes


def get_running_containers() -> set[str]:
    """Return currently running Docker container names (empty set if Docker isn't running)."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return set()
    try:
        res = subprocess.run(
            [docker_bin, "ps", "--format", "{{.Names}}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            return {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}
    except (OSError, subprocess.SubprocessError):
        pass
    return set()


def probe_tcp_port(port: int) -> bool:
    """Return True if a local process is actively listening on TCP `port` (works without root)."""
    for host, family in (("127.0.0.1", socket.AF_INET), ("::1", socket.AF_INET6)):
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(0.12)
            if sock.connect_ex((host, port)) == 0:
                return True
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return False


def identify_port_owner(port: int) -> str:
    """Best-effort lookup of the local process listening on TCP `port` (macOS/Linux lsof)."""
    lsof_bin = shutil.which("lsof")
    if not lsof_bin:
        return ""
    try:
        res = subprocess.run(
            [lsof_bin, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            if len(lines) >= 2:
                cols = lines[1].split()
                if len(cols) >= 2:
                    return f"{cols[0]} (PID {cols[1]})"
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _port_conflict_hint(port: int, owner: str = "", env_var: str = "") -> str:
    os_name = platform.system()
    owner_bit = f"Used by {owner}. " if owner else ""
    override_bit = f" You can override {env_var} in .env if needed." if env_var else ""
    if port == 53:
        base = "Disable systemd-resolved DNSStubListener=no on Linux or stop another DNS server." if os_name == "Linux" else "Another local DNS service is using port 53."
        return owner_bit + base
    if port in (80, 443):
        return owner_bit + "Another web server or reverse proxy (Nginx/Apache/Caddy/IIS) is already listening."
    if port == 5000 and os_name == "Darwin":
        return owner_bit + "macOS AirPlay Receiver uses port 5000 (System Settings -> General -> AirDrop & Handoff)." + override_bit
    if port == 3000:
        return owner_bit + "A local dev server (Node/Grafana) is already using port 3000." + override_bit
    return (owner_bit + f"Another local process is already listening on TCP port {port}." + override_bit).strip()


def _profile_ports(prof: str, env: dict[str, str] | None = None) -> list[int]:
    ports = list(APP_HOST_PORTS.get(prof, []))
    if env and prof in APP_PORT_ENV_OVERRIDES:
        env_key, default_port = APP_PORT_ENV_OVERRIDES[prof]
        raw = str(env.get(env_key, "")).strip()
        if raw.isdigit():
            custom_port = int(raw)
            if 1 <= custom_port <= 65535 and default_port in ports:
                ports = [custom_port if p == default_port else p for p in ports]
    return ports


def check_port_conflicts(
    enabled_profiles: list[str] | None = None,
    running_containers: set[str] | None = None,
    env: dict[str, str] | None = None,
) -> list[dict]:
    """Detect host TCP port conflicts for non-running selected apps (skips already-running stack containers)."""
    running = get_running_containers() if running_containers is None else running_containers
    profiles = list(APP_HOST_PORTS.keys()) if enabled_profiles is None else [p for p in enabled_profiles if p in APP_HOST_PORTS]

    # Probe each unique needed port once
    ports_to_check: set[int] = set()
    active_profiles: list[tuple[str, list[int]]] = []
    for prof in profiles:
        cname = APP_PRIMARY_CONTAINERS.get(prof, prof)
        if cname in running:
            continue
        p_list = _profile_ports(prof, env)
        active_profiles.append((prof, p_list))
        ports_to_check.update(p_list)

    busy_ports = {p for p in ports_to_check if probe_tcp_port(p)}
    owners = {p: identify_port_owner(p) for p in busy_ports}
    conflicts: list[dict] = []
    for prof, p_list in active_profiles:
        app_name = APP_BY_PROFILE[prof]["name"] if prof in APP_BY_PROFILE else prof
        env_key = APP_PORT_ENV_OVERRIDES[prof][0] if prof in APP_PORT_ENV_OVERRIDES else ""
        for port in p_list:
            if port in busy_ports:
                conflicts.append(
                    {
                        "profile": prof,
                        "name": app_name,
                        "port": port,
                        "process": owners.get(port, ""),
                        "env_var": env_key,
                        "hint": _port_conflict_hint(port, owner=owners.get(port, ""), env_var=env_key),
                    }
                )
    return conflicts


def build_stack_summary_text(env: dict[str, str], include_passwords: bool = False) -> str:
    """Build a clean, printable/copyable personal cheat sheet of URLs, paths, and login notes."""
    host_ip = env.get("HOST_IP") or "127.0.0.1"
    domain = env.get("LOCAL_DOMAIN") or "home.lan"
    auth_mode = (env.get("AUTH_MODE") or "simple").strip().lower()
    is_hardened = auth_mode == "hardened"
    use_shared = str(env.get("USE_SHARED_LOGIN", "true")).strip().lower() in ("true", "1", "yes")
    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    enabled_set = set(enabled_profiles)
    has_npm = "npm" in enabled_set

    lines = [
        "====================================================================",
        "  SMART HOME BOX — MY PERSONAL STACK CHEAT SHEET",
        f"  Generated: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "====================================================================",
        "",
        f"Host IP        : {host_ip}",
        f"Local Domain   : *.{domain}",
        f"Access Mode    : {'Hardened (Logins Everywhere)' if is_hardened else 'Simple / Internal-Only (Minimal Logins)'}",
        f"Repo Folder    : {STACK_DIR}",
        f"Docker Data    : {get_data_dir(env)} ({env.get('DATA_PATH', './data')})",
    ]
    if MEDIA_CONSUMERS & enabled_set:
        lines.append(f"Media Folder   : {env.get('MEDIA_PATH', './media')}")
    if "immich" in enabled_set:
        lines.append(f"Immich Photos  : {env.get('IMMICH_UPLOAD_PATH', './data/immich/library')}")

    if use_shared and (SHARED_LOGIN_PROFILES & enabled_set):
        pw_val = env.get("ADMIN_PASSWORD", "") if include_passwords else mask_secret(env.get("ADMIN_PASSWORD", ""))
        lines.extend(
            [
                "",
                "Universal Local Admin Login (Pi-hole, NPM, Paperless, Dozzle):",
                f"  Email        : {env.get('ADMIN_EMAIL') or env.get('NPM_EMAIL') or 'admin@home.lan'}",
                f"  Username     : {env.get('ADMIN_USER') or env.get('PAPERLESS_ADMIN_USER') or 'admin'}",
                f"  Password     : {pw_val or '(not set)'}",
            ]
        )

    lines.extend(["", f"Enabled Apps ({len(enabled_profiles)}):", "-" * 68])
    for app in APP_CATALOG:
        prof = app["profile"]
        if prof not in enabled_set:
            continue
        direct_tpl = app.get("direct_url_hardened") if (is_hardened and app.get("direct_url_hardened")) else app.get("direct_url", "")
        direct = direct_tpl.format(host_ip=host_ip) if direct_tpl else "(background / client app)"
        proxy_spec = app.get("proxy_hardened") if (is_hardened and app.get("proxy_hardened")) else app.get("proxy")
        proxy_str = f"  |  Proxy: http://{proxy_spec[0]}.{domain}" if (has_npm and proxy_spec) else ""

        if prof in SHARED_LOGIN_PROFILES and use_shared and (is_hardened or prof in ("pihole", "npm")):
            login_note = "Uses Universal Local Login"
        elif not is_hardened and prof in ("filebrowser", "stirling-pdf", "dozzle", "zigbee", "frigate", "paperless"):
            login_note = app.get("auth_simple", "No login (Simple mode)")
        else:
            login_note = app.get("auth_simple", "Account created on first visit")

        lines.append(f"• {app['name']}")
        lines.append(f"  URL   : {direct}{proxy_str}")
        lines.append(f"  Login : {login_note}")

    if "tailscale" in enabled_set:
        ts_ip, ts_url = get_tailscale_status()
        lines.extend(
            [
                "",
                "Tailscale Remote Access:",
                f"  Tailscale IP : {ts_ip or '(pending login)'}",
                f"  Routes       : {env.get('TS_ROUTES', DOCKER_SUBNET)}",
            ]
        )
        if ts_url:
            lines.append(f"  Sign-in URL  : {ts_url}")

    if "rustdesk" in enabled_set:
        rd_key = read_rustdesk_pubkey(wait_seconds=1, values=env)
        lines.extend(
            [
                "",
                "RustDesk Remote Desktop:",
                f"  ID / Relay   : {env.get('RUSTDESK_RELAY_HOST') or host_ip}",
                f"  Public Key   : {rd_key or '(pending — check data/rustdesk/id_ed25519.pub)'}",
            ]
        )

    lines.extend(
        [
            "",
            "Safe 1-Click Update Command:",
            "  Linux   : ./linux/homelab.sh update",
            "  macOS   : ./macos/homelab.sh update",
            "  Windows : .\\windows\\homelab.ps1 update",
            "  Any OS  : python3 setup.py --update",
            "",
            "Keep this cheat sheet private (store in Apple Notes / 1Password / Bitwarden).",
        ]
    )
    return "\n".join(lines) + "\n"


def ensure_app_directories(values: dict[str, str], enabled_profiles: list[str], create_media: bool = True) -> list[str]:
    """Pre-create user-owned host directories for selected apps so Docker doesn't create them as root."""
    selected = set(enabled_profiles)
    notes: list[str] = []

    def _mk(p: Path, label: str) -> None:
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
            notes.append(f"Created {label}: {p}")

    values["DATA_PATH"] = normalize_env_path(values.get("DATA_PATH", "./data"), "./data")
    data_dir = get_data_dir(values)
    if selected:
        _mk(data_dir, "Docker data folder")
        notes.extend(seed_starter_configs(data_dir, enabled_profiles))

    if create_media and (MEDIA_CONSUMERS & selected):
        values["MEDIA_PATH"] = normalize_env_path(values.get("MEDIA_PATH", "./media"), "./media")
        media_dir = Path(values["MEDIA_PATH"])
        if not media_dir.is_absolute():
            media_dir = STACK_DIR / media_dir
        _mk(media_dir, "media directory")
        if "audiobookshelf" in selected:
            _mk(media_dir / "audiobooks", "Audiobookshelf folder")
            _mk(media_dir / "podcasts", "Podcasts folder")

    if "immich" in selected:
        default_immich = f"{values['DATA_PATH']}/immich/library"
        values["IMMICH_UPLOAD_PATH"] = normalize_env_path(values.get("IMMICH_UPLOAD_PATH", default_immich), default_immich)
        immich_dir = Path(values["IMMICH_UPLOAD_PATH"])
        if not immich_dir.is_absolute():
            immich_dir = STACK_DIR / immich_dir
        _mk(immich_dir, "Immich photo library")

    if "paperless" in selected:
        _mk(data_dir / "paperless" / "consume", "Paperless consume inbox")

    if "filebrowser" in selected:
        _mk(data_dir / "filebrowser" / "database", "FileBrowser database folder")
        _mk(data_dir / "filebrowser" / "config", "FileBrowser config folder")

    if "seerr" in selected:
        _mk(data_dir / "seerr", "Seerr config folder")

    return notes


APP_CATEGORIES = [
    "Smart Home",
    "Media",
    "Tools & Files",
    "Networking & Remote Access",
    "Dashboard & Infrastructure",
]

APP_CATALOG = [
    # Smart Home
    {
        "profile": "homeassistant",
        "name": "Home Assistant",
        "category": "Smart Home",
        "desc": "Local smart home automation hub for lights, sensors, Matter & HomeKit (~350 MB RAM)",
        "ram": "medium",
        "ram_mb": 350,
        "containers": 1,
        "direct_url": "http://{host_ip}:8123",
        "proxy": ("ha", "http", "homeassistant", 8123),
        "auth_simple": "Account required by app",
        "url": "https://www.home-assistant.io/",
    },
    {
        "profile": "zigbee",
        "name": "Zigbee2MQTT (+ Mosquitto)",
        "category": "Smart Home",
        "desc": "Local MQTT broker & Zigbee hub for bulbs/sensors (~90 MB RAM)",
        "ram": "light",
        "ram_mb": 90,
        "containers": 2,
        "direct_url": "http://{host_ip}:8099",
        "proxy": ("zigbee", "http", "zigbee2mqtt", 8080),
        "auth_simple": "No login in simple mode",
        "url": "https://www.zigbee2mqtt.io/",
    },
    {
        "profile": "frigate",
        "name": "Frigate NVR (+ Mosquitto)",
        "category": "Smart Home",
        "desc": "Local AI security camera NVR (~500 MB-1.5 GB RAM; best w/ iGPU/Coral)",
        "ram": "heavy",
        "ram_mb": 900,
        "containers": 2,
        "direct_url": "http://{host_ip}:5080",
        "direct_url_hardened": "https://{host_ip}:8971",
        "proxy": ("cameras", "http", "frigate", 5000),
        "proxy_hardened": ("cameras", "https", "frigate", 8971),
        "auth_simple": "No login on :5080 in simple mode",
        "url": "https://frigate.video/",
    },
    {
        "profile": "scrypted",
        "name": "Scrypted",
        "category": "Smart Home",
        "desc": "Fast HomeKit Secure Video & Google camera bridge (~150 MB RAM)",
        "ram": "light",
        "ram_mb": 150,
        "containers": 1,
        "direct_url": "https://{host_ip}:10443",
        "proxy": ("scrypted", "http", "scrypted", 11080),
        "auth_simple": "Account required by app",
        "url": "https://www.scrypted.app/",
    },
    # Media
    {
        "profile": "jellyfin",
        "name": "Jellyfin",
        "category": "Media",
        "desc": "Self-hosted movies, TV shows, music & Live TV streaming (~250 MB RAM)",
        "ram": "medium",
        "ram_mb": 250,
        "containers": 1,
        "direct_url": "http://{host_ip}:8096",
        "proxy": ("jellyfin", "http", "jellyfin", 8096),
        "auth_simple": "Account required by app",
        "url": "https://jellyfin.org/",
    },
    {
        "profile": "iptv",
        "name": "Rebel IPTV",
        "category": "Media",
        "desc": "Live TV M3U/XMLTV/HDHomeRun tuner server for Jellyfin (~80 MB RAM)",
        "ram": "light",
        "ram_mb": 80,
        "containers": 1,
        "direct_url": "http://{host_ip}:8082",
        "proxy": ("iptv", "http", "iptv", 8080),
        "auth_simple": "No login by default",
        "url": "https://rebeliptv.com/",
    },
    {
        "profile": "immich",
        "name": "Immich Photos",
        "category": "Media",
        "desc": "Self-hosted Google Photos backup & AI search (4 containers, ~1.5-2 GB RAM)",
        "ram": "heavy",
        "ram_mb": 1700,
        "containers": 4,
        "direct_url": "http://{host_ip}:2283",
        "proxy": ("photos", "http", "immich-server", 2283),
        "auth_simple": "Account required by app",
        "url": "https://immich.app/",
    },
    {
        "profile": "audiobookshelf",
        "name": "Audiobookshelf",
        "category": "Media",
        "desc": "Self-hosted audiobooks & podcasts server (~80 MB RAM)",
        "ram": "light",
        "ram_mb": 80,
        "containers": 1,
        "direct_url": "http://{host_ip}:13378",
        "proxy": ("books", "http", "audiobookshelf", 80),
        "auth_simple": "Account required by app",
        "url": "https://www.audiobookshelf.org/",
    },
    {
        "profile": "seerr",
        "name": "Seerr (ex-Jellyseerr)",
        "category": "Media",
        "desc": "Family movie & TV request portal for Jellyfin — official successor to Jellyseerr (~120 MB RAM)",
        "ram": "light",
        "ram_mb": 120,
        "containers": 1,
        "direct_url": "http://{host_ip}:5055",
        "proxy": ("requests", "http", "seerr", 5055),
        "auth_simple": "Uses Jellyfin sign-in",
        "url": "https://docs.seerr.dev/",
    },
    # Tools & Files
    {
        "profile": "filebrowser",
        "name": "FileBrowser",
        "category": "Tools & Files",
        "desc": "Web file manager to upload & organize MEDIA_PATH (~30 MB RAM)",
        "ram": "light",
        "ram_mb": 30,
        "containers": 1,
        "direct_url": "http://{host_ip}:8085",
        "proxy": ("files", "http", "filebrowser", 80),
        "auth_simple": "No login in simple mode",
        "url": "https://filebrowser.org/",
    },
    {
        "profile": "stirling-pdf",
        "name": "Stirling-PDF",
        "category": "Tools & Files",
        "desc": "Private local PDF toolkit: merge, split, OCR & sign (~350 MB RAM)",
        "ram": "medium",
        "ram_mb": 350,
        "containers": 1,
        "direct_url": "http://{host_ip}:8086",
        "proxy": ("pdf", "http", "stirling-pdf", 8080),
        "auth_simple": "No login in simple mode",
        "url": "https://www.stirlingpdf.com/",
    },
    {
        "profile": "vaultwarden",
        "name": "Vaultwarden",
        "category": "Tools & Files",
        "desc": "Bitwarden-compatible password manager (~30 MB RAM; needs HTTPS)",
        "ram": "light",
        "ram_mb": 30,
        "containers": 1,
        "direct_url": "http://{host_ip}:8222",
        "proxy": ("vault", "http", "vaultwarden", 80),
        "auth_simple": "Account required (password vault)",
        "url": "https://github.com/dani-garcia/vaultwarden",
    },
    {
        "profile": "mealie",
        "name": "Mealie",
        "category": "Tools & Files",
        "desc": "Family recipe book, meal planner & grocery lists (~120 MB RAM)",
        "ram": "light",
        "ram_mb": 120,
        "containers": 1,
        "direct_url": "http://{host_ip}:9925",
        "proxy": ("recipes", "http", "mealie", 9000),
        "auth_simple": "Account required by app",
        "url": "https://mealie.io/",
    },
    {
        "profile": "paperless",
        "name": "Paperless-ngx",
        "category": "Tools & Files",
        "desc": "Document scanner, OCR & searchable PDF archive (2 cont., ~400 MB RAM)",
        "ram": "medium",
        "ram_mb": 400,
        "containers": 2,
        "direct_url": "http://{host_ip}:8010",
        "proxy": ("docs", "http", "paperless", 8000),
        "auth_simple": "Auto-login (no prompt) in simple mode",
        "url": "https://docs.paperless-ngx.com/",
    },
    # Networking & Remote Access
    {
        "profile": "pihole",
        "name": "Pi-hole v6",
        "category": "Networking & Remote Access",
        "desc": "Network-wide DNS ad-blocker & *.home.lan local DNS (~80 MB RAM)",
        "ram": "light",
        "ram_mb": 80,
        "containers": 1,
        "direct_url": "http://{host_ip}:8053/admin",
        "proxy": ("pihole", "http", "pihole", 80),
        "auth_simple": "Admin password in .env",
        "url": "https://pi-hole.net/",
    },
    {
        "profile": "npm",
        "name": "Nginx Proxy Manager",
        "category": "Networking & Remote Access",
        "desc": "Reverse proxy for friendly *.home.lan domains & SSL (~120 MB RAM)",
        "ram": "light",
        "ram_mb": 120,
        "containers": 1,
        "direct_url": "http://{host_ip}:81",
        "proxy": ("proxy", "http", "nginx-proxy-manager", 81),
        "auth_simple": "Admin login (auto-wired by setup.py)",
        "url": "https://nginxproxymanager.com/",
    },
    {
        "profile": "tailscale",
        "name": "Tailscale",
        "category": "Networking & Remote Access",
        "desc": "Private WireGuard mesh VPN & subnet router, zero port forwarding (~60 MB RAM)",
        "ram": "light",
        "ram_mb": 60,
        "containers": 1,
        "direct_url": "",
        "proxy": None,
        "auth_simple": "Tailscale account sign-in",
        "url": "https://tailscale.com/",
    },
    {
        "profile": "rustdesk",
        "name": "RustDesk Server (hbbs + hbbr)",
        "category": "Networking & Remote Access",
        "desc": "Private key-encrypted remote desktop ID & relay server (~40 MB RAM)",
        "ram": "light",
        "ram_mb": 40,
        "containers": 2,
        "direct_url": "",
        "proxy": None,
        "auth_simple": "Ed25519 key-only (-k _)",
        "url": "https://rustdesk.com/",
    },
    # Dashboard & Infrastructure
    {
        "profile": "homepage",
        "name": "Homepage",
        "category": "Dashboard & Infrastructure",
        "desc": "Unified startpage dashboard with live container stats & widgets (~90 MB RAM)",
        "ram": "light",
        "ram_mb": 90,
        "containers": 1,
        "direct_url": "http://{host_ip}:3000",
        "proxy": ("home", "http", "homepage", 3000),
        "auth_simple": "No login",
        "url": "https://gethomepage.dev/",
    },
    {
        "profile": "portainer",
        "name": "Portainer CE",
        "category": "Dashboard & Infrastructure",
        "desc": "Visual Docker container, log, volume & stack manager (~70 MB RAM)",
        "ram": "light",
        "ram_mb": 70,
        "containers": 1,
        "direct_url": "https://{host_ip}:9443",
        "proxy": ("portainer", "http", "portainer", 9000),
        "auth_simple": "Create admin on 1st visit (:9443 within 5 min)",
        "url": "https://www.portainer.io/",
    },
    {
        "profile": "uptime-kuma",
        "name": "Uptime Kuma v2",
        "category": "Dashboard & Infrastructure",
        "desc": "Service uptime monitor, status pages & alerts (~110 MB RAM)",
        "ram": "light",
        "ram_mb": 110,
        "containers": 1,
        "direct_url": "http://{host_ip}:3001",
        "proxy": ("uptime", "http", "uptime-kuma", 3001),
        "auth_simple": "1-click 'Disable Auth' in UI Settings",
        "url": "https://uptime.kuma.pet/",
    },
    {
        "profile": "beszel",
        "name": "Beszel (Hub + Agent)",
        "category": "Dashboard & Infrastructure",
        "desc": "Lightweight host CPU, RAM, disk & temperature telemetry (~60 MB RAM)",
        "ram": "light",
        "ram_mb": 60,
        "containers": 2,
        "direct_url": "http://{host_ip}:8090",
        "proxy": ("metrics", "http", "beszel", 8090),
        "auth_simple": "Account required by app",
        "url": "https://beszel.dev/",
    },
    {
        "profile": "dozzle",
        "name": "Dozzle",
        "category": "Dashboard & Infrastructure",
        "desc": "Instant real-time browser log viewer for Docker containers (~20 MB RAM)",
        "ram": "light",
        "ram_mb": 20,
        "containers": 1,
        "direct_url": "http://{host_ip}:8888",
        "proxy": ("logs", "http", "dozzle", 8080),
        "auth_simple": "No login in simple mode",
        "url": "https://dozzle.dev/",
    },
    {
        "profile": "diun",
        "name": "Diun",
        "category": "Dashboard & Infrastructure",
        "desc": "Daily background Docker image update notifier (~25 MB RAM)",
        "ram": "light",
        "ram_mb": 25,
        "containers": 1,
        "direct_url": "",
        "proxy": None,
        "auth_simple": "Background daemon (no UI)",
        "url": "https://crazymax.dev/diun/",
    },
]

# Backwards-compatible alias
OPTIONAL_APPS = APP_CATALOG

APP_BY_PROFILE = {app["profile"]: app for app in APP_CATALOG}

APP_PRESETS: dict[str, list[str]] = {
    "starter": ["homepage", "homeassistant", "pihole", "npm", "tailscale", "portainer"],
    "media": [
        "homepage",
        "homeassistant",
        "jellyfin",
        "iptv",
        "filebrowser",
        "stirling-pdf",
        "pihole",
        "npm",
        "tailscale",
        "portainer",
    ],
    "classic": [
        "homepage",
        "homeassistant",
        "jellyfin",
        "iptv",
        "filebrowser",
        "stirling-pdf",
        "pihole",
        "npm",
        "tailscale",
        "rustdesk",
        "portainer",
        "uptime-kuma",
        "beszel",
        "dozzle",
        "diun",
    ],
    "all": [app["profile"] for app in APP_CATALOG],
    "none": [],
}

SOCKET_PROXY_CONSUMERS = {"homepage", "uptime-kuma", "beszel", "dozzle", "diun"}
MEDIA_CONSUMERS = {"jellyfin", "filebrowser", "audiobookshelf"}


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
        raw_err = (res.stderr or "").strip()
        if "permission denied" in raw_err.lower() and "docker.sock" in raw_err.lower():
            return (
                False,
                "Permission denied on /var/run/docker.sock — run `newgrp docker` (or log out & back in, or use `./linux/homelab.sh`).",
            )
        err = raw_err.splitlines()
        return False, err[-1] if err else "Docker daemon is not responding."
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def check_snap_docker_linux() -> str:
    """Return a warning message if Ubuntu Snap Docker is installed (especially alongside APT Docker)."""
    if platform.system() != "Linux":
        return ""
    has_snap = Path("/snap/bin/docker").exists()
    has_apt = Path("/usr/bin/docker").exists()
    if has_snap and has_apt:
        return (
            "Both Snap Docker (/snap/bin/docker) and APT Docker (/usr/bin/docker) are installed and can fight over "
            "/var/run/docker.sock and ports. Fix: sudo snap stop docker && sudo snap remove docker && sudo systemctl restart docker"
        )
    if has_snap:
        return (
            "Ubuntu Snap Docker (/snap/bin/docker) detected — it can break bind mounts outside $HOME and lacks a default 'docker' group. "
            "Recommended: sudo snap stop docker && sudo snap remove docker && bash linux/bootstrap.sh"
        )
    return ""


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
LOCAL_DOMAIN={g("LOCAL_DOMAIN", "home.lan")}

# Access & Login Mode ("simple" = internal-only minimal logins; "hardened" = logins everywhere)
AUTH_MODE={g("AUTH_MODE", "simple")}

# Universal Local Admin Login (optional shortcut shared across Pi-hole, NPM, Paperless & Dozzle)
USE_SHARED_LOGIN={g("USE_SHARED_LOGIN", "true")}
ADMIN_EMAIL={g("ADMIN_EMAIL", "admin@home.lan")}
ADMIN_USER={g("ADMIN_USER", "admin")}
ADMIN_PASSWORD={g("ADMIN_PASSWORD", "")}

# Selected Apps (EVERY app is bespoke via Docker Compose profiles — run `python3 setup.py --apps`)
COMPOSE_PROFILES={g("COMPOSE_PROFILES", "")}

# Home Assistant & Linux Hardware Overrides (auto-managed in COMPOSE_FILE by setup.py)
HA_NETWORK_MODE={g("HA_NETWORK_MODE", "bridge")}
HA_UPSTREAM_HOST={g("HA_UPSTREAM_HOST", "homeassistant")}
ENABLE_LINUX_IGPU={g("ENABLE_LINUX_IGPU", "false")}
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

# Base Install Folder (optional single root; "." = repo folder) & Docker Data / Media paths.
INSTALL_DIR={g("INSTALL_DIR", ".")}
DATA_PATH={g("DATA_PATH", "./data")}

# Host folder containing your Movies/TV library for Jellyfin / FileBrowser / Audiobookshelf.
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
# Auth-Mode Controlled App Flags (managed automatically from AUTH_MODE)
# -----------------------------------------------------------------------------
DOZZLE_AUTH_PROVIDER={g("DOZZLE_AUTH_PROVIDER", "none")}
DOZZLE_BIND_IP={g("DOZZLE_BIND_IP", "0.0.0.0")}
DOZZLE_PASSWORD={g("DOZZLE_PASSWORD", "")}
FILEBROWSER_NOAUTH={g("FILEBROWSER_NOAUTH", "true")}
STIRLING_ENABLE_SECURITY={g("STIRLING_ENABLE_SECURITY", "false")}
PAPERLESS_AUTO_LOGIN_USERNAME={g("PAPERLESS_AUTO_LOGIN_USERNAME", "admin")}
FRIGATE_HTTP_BIND_IP={g("FRIGATE_HTTP_BIND_IP", "0.0.0.0")}
ZIGBEE_AUTH_TOKEN={g("ZIGBEE_AUTH_TOKEN", "")}

# -----------------------------------------------------------------------------
# Beszel Agent & Diun Update Notifier
# -----------------------------------------------------------------------------
BESZEL_KEY={g("BESZEL_KEY", "")}
BESZEL_TOKEN={g("BESZEL_TOKEN", "")}
DIUN_SCHEDULE={g("DIUN_SCHEDULE", "0 8 * * *")}
DIUN_DISCORD_WEBHOOK={g("DIUN_DISCORD_WEBHOOK", "")}
DIUN_NTFY_ENDPOINT={g("DIUN_NTFY_ENDPOINT", "https://ntfy.sh")}
DIUN_NTFY_TOPIC={g("DIUN_NTFY_TOPIC", "")}

# -----------------------------------------------------------------------------
# App-Specific Settings
# -----------------------------------------------------------------------------
IMMICH_VERSION={g("IMMICH_VERSION", "release")}
IMMICH_DB_PASSWORD={g("IMMICH_DB_PASSWORD", "changeme-immich-db")}
IMMICH_UPLOAD_PATH={g("IMMICH_UPLOAD_PATH", "./data/immich/library")}
VAULTWARDEN_SIGNUPS={g("VAULTWARDEN_SIGNUPS", "true")}
MEALIE_ALLOW_SIGNUP={g("MEALIE_ALLOW_SIGNUP", "true")}
PAPERLESS_SECRET_KEY={g("PAPERLESS_SECRET_KEY", "changeme-paperless-secret-key")}
PAPERLESS_ADMIN_USER={g("PAPERLESS_ADMIN_USER", "admin")}
PAPERLESS_ADMIN_PASSWORD={g("PAPERLESS_ADMIN_PASSWORD", "changeme-paperless")}
PAPERLESS_OCR_LANGUAGE={g("PAPERLESS_OCR_LANGUAGE", "eng")}
ZIGBEE_DEVICE={g("ZIGBEE_DEVICE", "/dev/ttyACM0")}
ZIGBEE_SERIAL_PORT={g("ZIGBEE_SERIAL_PORT", "/dev/ttyACM0")}

# Optional Host Port Overrides (defaults avoid macOS AirPlay :5000, :8080 & :8081 collisions)
HOMEPAGE_PORT={g("HOMEPAGE_PORT", "3000")}
IPTV_PORT={g("IPTV_PORT", "8082")}
DOZZLE_PORT={g("DOZZLE_PORT", "8888")}
ZIGBEE_PORT={g("ZIGBEE_PORT", "8099")}
FRIGATE_HTTP_PORT={g("FRIGATE_HTTP_PORT", "5080")}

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


LEGACY_PROFILE_ALIASES: dict[str, str] = {
    "jellyseerr": "seerr",
}


def parse_profiles(raw: str) -> list[str]:
    valid = {app["profile"] for app in APP_CATALOG}
    ordered: list[str] = []
    for item in raw.split(","):
        p = item.strip().lower()
        p = LEGACY_PROFILE_ALIASES.get(p, p)
        if p in valid and p not in ordered:
            ordered.append(p)
    return ordered


def estimate_ram_mb(profiles: list[str]) -> int:
    total = sum(APP_BY_PROFILE[p]["ram_mb"] for p in profiles if p in APP_BY_PROFILE)
    if SOCKET_PROXY_CONSUMERS.intersection(profiles):
        total += 15  # docker-socket-proxy
    return total


def apply_auth_mode_env(auth_mode: str, values: dict[str, str], enabled: list[str]) -> list[str]:
    """Configure simple (internal-only, minimal logins) vs hardened (logins everywhere) flags."""
    mode = "hardened" if str(auth_mode).strip().lower() == "hardened" else "simple"
    values["AUTH_MODE"] = mode
    notes: list[str] = []

    # Backend database/signing secrets are always auto-generated silently so containers boot cleanly
    if "immich" in enabled and values.get("IMMICH_DB_PASSWORD", "") in ("", "changeme-immich-db"):
        values["IMMICH_DB_PASSWORD"] = generate_password(24)
        notes.append("Auto-generated internal IMMICH_DB_PASSWORD in .env")
    if "paperless" in enabled:
        if values.get("PAPERLESS_SECRET_KEY", "") in ("", "changeme-paperless-secret-key"):
            values["PAPERLESS_SECRET_KEY"] = generate_password(40)
            notes.append("Auto-generated internal PAPERLESS_SECRET_KEY in .env")
        if values.get("PAPERLESS_ADMIN_PASSWORD", "") in ("", "changeme-paperless"):
            pw = generate_password(18)
            values["PAPERLESS_ADMIN_PASSWORD"] = pw
            if mode == "hardened":
                notes.append(f"Generated Paperless-ngx login -> admin / {pw}")

    if mode == "simple":
        values["FILEBROWSER_NOAUTH"] = "true"
        values["STIRLING_ENABLE_SECURITY"] = "false"
        values["PAPERLESS_AUTO_LOGIN_USERNAME"] = values.get("PAPERLESS_ADMIN_USER", "admin") or "admin"
        values["FRIGATE_HTTP_BIND_IP"] = "0.0.0.0"
        values["DOZZLE_AUTH_PROVIDER"] = "none"
        values["DOZZLE_BIND_IP"] = "0.0.0.0"
        values["ZIGBEE_AUTH_TOKEN"] = ""
    else:
        values["FILEBROWSER_NOAUTH"] = "false"
        values["STIRLING_ENABLE_SECURITY"] = "true"
        values["PAPERLESS_AUTO_LOGIN_USERNAME"] = ""
        values["FRIGATE_HTTP_BIND_IP"] = "127.0.0.1"
        if "zigbee" in enabled and not values.get("ZIGBEE_AUTH_TOKEN", "").strip():
            values["ZIGBEE_AUTH_TOKEN"] = generate_password(24)
            notes.append("Generated random ZIGBEE_AUTH_TOKEN in .env (protects Zigbee2MQTT UI)")
        if "dozzle" not in enabled:
            values["DOZZLE_AUTH_PROVIDER"] = "none"
            values["DOZZLE_BIND_IP"] = "127.0.0.1"

    return notes


def ensure_optional_secrets(values: dict[str, str], enabled: list[str]) -> list[str]:
    """Backwards-compatible wrapper that applies AUTH_MODE flags & required secrets."""
    return apply_auth_mode_env(values.get("AUTH_MODE", "simple"), values, enabled)


def write_diun_env_file(values: dict[str, str], enabled_profiles: list[str] | None = None) -> list[str]:
    """Write non-empty Diun notifier env vars to chmod-600 data/diun/diun.env (avoids empty-var crashes)."""
    notes: list[str] = []
    if enabled_profiles is not None and "diun" not in enabled_profiles:
        return notes

    data_dir = get_data_dir(values)
    diun_dir = data_dir / "diun"
    diun_env = diun_dir / "diun.env"
    lines: list[str] = []
    active_notifiers: list[str] = []

    discord_url = sanitize_env_value(values.get("DIUN_DISCORD_WEBHOOK", ""))
    ntfy_topic = sanitize_env_value(values.get("DIUN_NTFY_TOPIC", ""))
    ntfy_endpoint = sanitize_env_value(values.get("DIUN_NTFY_ENDPOINT", "")) or "https://ntfy.sh"

    if discord_url:
        lines.append(f"DIUN_NOTIF_DISCORD_WEBHOOKURL={discord_url}")
        active_notifiers.append("Discord")
    if ntfy_topic:
        lines.append(f"DIUN_NOTIF_NTFY_ENDPOINT={ntfy_endpoint}")
        lines.append(f"DIUN_NOTIF_NTFY_TOPIC={ntfy_topic}")
        active_notifiers.append(f"ntfy ({ntfy_topic})")

    diun_dir.mkdir(parents=True, exist_ok=True)
    if platform.system() != "Windows":
        try:
            os.chmod(diun_dir, 0o700)
        except OSError:
            pass
    header = "# Generated by setup.py — only non-empty Diun notifiers are written here\n"
    diun_env.write_text(header + ("\n".join(lines) + "\n" if lines else ""), encoding="utf-8")
    if platform.system() != "Windows":
        try:
            os.chmod(diun_env, 0o600)
        except OSError:
            pass

    if active_notifiers:
        notes.append(f"Configured Diun alerts ({', '.join(active_notifiers)}) in data/diun/diun.env (chmod 600)")
    else:
        notes.append("Diun configured in log-only mode (add Discord/ntfy anytime via setup.py)")
    return notes


def ensure_dozzle_auth(values: dict[str, str], enabled_profiles: list[str] | None = None) -> list[str]:
    """In hardened mode with Dozzle enabled, provision bcrypt data/dozzle/users.yml."""
    notes: list[str] = []
    if enabled_profiles is not None and "dozzle" not in enabled_profiles:
        return notes
    if values.get("AUTH_MODE", "simple").strip().lower() != "hardened":
        values["DOZZLE_AUTH_PROVIDER"] = "none"
        values["DOZZLE_BIND_IP"] = "0.0.0.0"
        return notes

    data_dir = get_data_dir(values)
    dozzle_dir = data_dir / "dozzle"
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

    # Fail closed in hardened mode: keep Dozzle strictly loopback-only if auth could not be provisioned
    values["DOZZLE_AUTH_PROVIDER"] = "none"
    values["DOZZLE_BIND_IP"] = "127.0.0.1"
    notes.append("Dozzle auth not provisioned yet; kept Dozzle loopback-only (127.0.0.1:8888)")
    return notes


def _walkthrough_each_app(current_profiles: list[str]) -> list[str]:
    """Ask yes/no for every single app individually, grouped by category."""
    current_set = set(current_profiles)
    chosen: set[str] = set()
    print(
        dim(
            "\n  Going through each app one by one (press Enter to keep default [Y/n] or [y/N]).\n"
            "  Nothing is installed unless you choose Yes! Shared helpers (Mosquitto / Socket Proxy)\n"
            "  are added automatically only when an app you choose needs them."
        )
    )
    for cat in APP_CATEGORIES:
        cat_apps = [a for a in APP_CATALOG if a["category"] == cat]
        print(f"\n  {cyan(f'=== {cat} ===')}")
        for app in cat_apps:
            default_yes = app["profile"] in current_set
            tag = yellow(" (heavy)") if app["ram"] == "heavy" else ""
            hint = f"{app['desc']}  |  Simple mode: {app['auth_simple']}"
            if prompt_yes_no(f"Install {app['name']}{tag}?", default=default_yes, hint=hint):
                chosen.add(app["profile"])
    return [a["profile"] for a in APP_CATALOG if a["profile"] in chosen]


def prompt_app_selection(current_profiles: list[str], ask_mode_choice: bool = True) -> list[str]:
    """Bespoke per-app selector supporting one-by-one walkthrough OR fast toggle checklist."""
    selected = set(current_profiles)

    if ask_mode_choice:
        print(
            dim(
                "  Every single app is optional (0 MB RAM until selected). Choose how you want to pick:\n"
                "    1. Ask me about each app one-by-one (fully bespoke Y/n walkthrough)  [Recommended]\n"
                "    2. Interactive checklist (toggle by number or start from a preset)"
            )
        )
        mode_raw = input(f"  {bold('Selection style')} [1]: ").strip().lower()
        if mode_raw in ("", "1", "walk", "each", "bespoke"):
            ordered = _walkthrough_each_app(current_profiles)
            if {"immich", "frigate"}.issubset(set(ordered)):
                print(
                    yellow(
                        "\n  Heads up: Running both Immich (ML) and Frigate (AI NVR) together can push an 8 GB RAM NUC."
                    )
                )
            return ordered

    while True:
        ram_gb = estimate_ram_mb(list(selected)) / 1024.0
        print(f"\n  {bold('Selected:')} {len(selected)}/{len(APP_CATALOG)} apps  |  {bold('Est. idle RAM:')} ~{ram_gb:.2f} GB")
        idx = 1
        index_map: dict[int, str] = {}
        for cat in APP_CATEGORIES:
            print(f"\n  {cyan(cat)}")
            for app in APP_CATALOG:
                if app["category"] != cat:
                    continue
                index_map[idx] = app["profile"]
                is_on = app["profile"] in selected
                status = green("[ON] ") if is_on else dim("[OFF]")
                tag = yellow(" (heavy)") if app["ram"] == "heavy" else ""
                print(f"  {bold(f'{idx:>2}')}. {status} {bold(app['name'])}{tag} — {dim(app['desc'])}")
                idx += 1

        print(
            dim(
                "\n  Commands: numbers to toggle (e.g. '1 5 15 16'), 'walk' (ask each app Y/n),\n"
                "            presets: 'starter', 'media', 'classic', 'all', 'none' | Enter when done."
            )
        )
        raw = input(f"  {bold('Toggle apps')}: ").strip().lower()
        if not raw:
            break
        if raw == "walk":
            selected = set(_walkthrough_each_app([a["profile"] for a in APP_CATALOG if a["profile"] in selected]))
            continue
        if raw in APP_PRESETS:
            selected = set(APP_PRESETS[raw])
            continue

        tokens = re.split(r"[\s,]+", raw)
        invalid = []
        for tok in tokens:
            if tok.isdigit() and int(tok) in index_map:
                prof = index_map[int(tok)]
                if prof in selected:
                    selected.remove(prof)
                else:
                    selected.add(prof)
            elif tok in APP_BY_PROFILE:
                if tok in selected:
                    selected.remove(tok)
                else:
                    selected.add(tok)
            else:
                invalid.append(tok)
        if invalid:
            print(yellow(f"  Ignored unrecognized entries: {', '.join(invalid)}"))

    ordered = [app["profile"] for app in APP_CATALOG if app["profile"] in selected]
    if {"immich", "frigate"}.issubset(selected):
        print(
            yellow(
                "  Heads up: Running both Immich (ML) and Frigate (AI NVR) together can push an 8 GB RAM NUC.\n"
                "            Consider 16 GB RAM, or stop one in Portainer when not needed."
            )
        )
    return ordered


def prompt_optional_profiles(current_profiles: list[str]) -> list[str]:
    """Backwards-compatible alias for prompt_app_selection."""
    return prompt_app_selection(current_profiles, ask_mode_choice=False)


def wire_nginx_proxy_manager(
    npm_url: str,
    email: str,
    password: str,
    domain: str,
    enabled_profiles: list[str] | None = None,
    ha_upstream_host: str = "homeassistant",
    auth_mode: str = "simple",
) -> bool:
    enabled_set = set(enabled_profiles or [])
    if "npm" not in enabled_set:
        print(dim("\n==> Skipping Nginx Proxy Manager wiring ('npm' is not enabled in COMPOSE_PROFILES)."))
        return True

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
    is_hardened = str(auth_mode).strip().lower() == "hardened"
    routes: list[tuple[str, str, str, int]] = []
    for app in APP_CATALOG:
        prof = app["profile"]
        if prof not in enabled_set:
            continue
        proxy_spec = app.get("proxy_hardened") if (is_hardened and app.get("proxy_hardened")) else app.get("proxy")
        if not proxy_spec:
            continue
        sub, scheme, fwd_host, fwd_port = proxy_spec
        if prof == "homeassistant":
            fwd_host = ha_fwd_host
        routes.append((f"{sub}.{domain}", scheme, fwd_host, fwd_port))

    print(f"==> Wiring {len(routes)} reverse proxy host(s) for *.{domain} (WebSockets enabled)...")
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


def read_rustdesk_pubkey(wait_seconds: int = 8, values: dict[str, str] | None = None) -> str:
    pubkey_file = get_data_dir(values) / "rustdesk" / "id_ed25519.pub"
    for _ in range(wait_seconds):
        if pubkey_file.is_file() and pubkey_file.stat().st_size > 0:
            return pubkey_file.read_text(encoding="utf-8", errors="ignore").strip()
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
    auth_mode = (env.get("AUTH_MODE") or "simple").strip().lower()
    is_hardened = auth_mode == "hardened"
    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    enabled_set = set(enabled_profiles)
    has_npm = "npm" in enabled_set

    banner("Smart Home Box — Bespoke Stack Ready!")
    print(f"  Enabled Apps        : {len(enabled_profiles)} selected  |  Access Mode: {bold(auth_mode)}")

    if not enabled_profiles:
        print(yellow("\n  No apps are currently selected. Run `python3 setup.py --apps` to pick your stack.\n"))
        return

    print(bold("\nYour Enabled Services:"))
    for app in APP_CATALOG:
        prof = app["profile"]
        if prof not in enabled_set:
            continue
        direct_tpl = app.get("direct_url_hardened") if (is_hardened and app.get("direct_url_hardened")) else app.get("direct_url", "")
        direct = direct_tpl.format(host_ip=host_ip) if direct_tpl else "(background / client app)"
        proxy_spec = app.get("proxy_hardened") if (is_hardened and app.get("proxy_hardened")) else app.get("proxy")
        proxy_str = f"  |  http://{proxy_spec[0]}.{domain}" if (has_npm and proxy_spec) else ""
        print(f"  {app['name']:<28}: {direct:<28}{proxy_str}")

    if "tailscale" in enabled_set:
        ts_routes = env.get("TS_ROUTES") or DOCKER_SUBNET
        ts_extra = env.get("TS_EXTRA_ARGS") or ""
        ts_ip, ts_login_url = get_tailscale_status()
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
        if "pihole" in enabled_set:
            print(f"  Pi-hole Split DNS   : Point Tailscale DNS to {host_ip} (or {PIHOLE_STATIC_IP})")

    if "rustdesk" in enabled_set:
        rd_relay = env.get("RUSTDESK_RELAY_HOST") or host_ip
        rd_key = read_rustdesk_pubkey(wait_seconds=6, values=env)
        print(bold("\nRustDesk Server (Private Encrypted-Only — LAN & Tailscale):"))
        print(f"  ID / Relay Server   : {rd_relay}  (or rustdesk.{domain} / {RUSTDESK_HBBS_STATIC_IP})")
        if rd_key:
            print(f"  Public Key          : {green(rd_key)}")
        else:
            print(f"  Public Key          : {yellow('Pending — check data/rustdesk/id_ed25519.pub')}")

    if "filebrowser" in enabled_set:
        if env.get("FILEBROWSER_NOAUTH", "false").lower() == "true":
            print(bold("\nFileBrowser:"))
            print(f"  Access              : {green('No login (internal-only simple mode)')}")
        else:
            fb_pw = get_filebrowser_initial_password()
            if fb_pw:
                print(bold("\nFileBrowser First-Boot Login:"))
                print(f"  Username / Password : admin / {green(fb_pw)}  (change in FileBrowser -> Settings)")

    if "dozzle" in enabled_set:
        if not is_hardened:
            print(bold("\nDozzle Log Viewer:"))
            print(f"  Access              : {green('No login (internal-only simple mode)')}")
        elif env.get("DOZZLE_AUTH_PROVIDER") == "simple" and env.get("DOZZLE_PASSWORD"):
            print(bold("\nDozzle Log Viewer Login (bcrypt auth enabled):"))
            print(f"  Username / Password : admin / {green(env['DOZZLE_PASSWORD'])}  (stored in data/dozzle/users.yml)")
        else:
            print(bold("\nDozzle Log Viewer:"))
            print("  Access              : Loopback-only (127.0.0.1:8888) until auth is enabled")

    if "zigbee" in enabled_set and is_hardened and env.get("ZIGBEE_AUTH_TOKEN"):
        print(bold("\nZigbee2MQTT Frontend Auth Token:"))
        print(f"  Token               : {green(env['ZIGBEE_AUTH_TOKEN'])}")

    if "paperless" in enabled_set:
        print(bold("\nPaperless-ngx:"))
        if not is_hardened:
            print(f"  Access              : {green('Auto-login enabled as admin (no login screen)')}")
        else:
            print(f"  Admin Login         : admin / {green(env.get('PAPERLESS_ADMIN_PASSWORD', '(see .env)'))}")

    if "diun" in enabled_set:
        notifs = []
        if env.get("DIUN_DISCORD_WEBHOOK"):
            notifs.append("Discord")
        if env.get("DIUN_NTFY_TOPIC"):
            notifs.append(f"ntfy ({env['DIUN_NTFY_TOPIC']})")
        print(bold("\nDiun Update Notifier:"))
        print(f"  Schedule / Alerts   : {env.get('DIUN_SCHEDULE', '0 8 * * *')}  |  {', '.join(notifs) if notifs else 'Container logs only (no webhook set)'}")
        print("  Apply Updates       : Run ./linux/homelab.sh update, ./macos/homelab.sh update, or .\\windows\\homelab.ps1 update")

    if "homeassistant" in enabled_set:
        ha_mode = env.get("HA_NETWORK_MODE", "bridge")
        print(bold("\nHome Assistant Networking:"))
        if ha_mode == "host":
            print(f"  Mode                : {green('Host Networking (network_mode: host)')} — full LAN mDNS/SSDP/Matter/HomeKit discovery")
            print("  Companion Services  : Connect HA to MQTT/Frigate/Jellyfin via 127.0.0.1:<port> (e.g., 127.0.0.1:1883)")
        else:
            print(f"  Mode                : {yellow('Docker Bridge (smarthome)')} — add LAN devices by IP, or use Host mode on Linux")

    print(bold("\nQuick Next Steps:"))
    step_n = 1
    if {"jellyfin", "iptv"}.issubset(enabled_set):
        print(f"  {step_n}. Jellyfin -> Live TV -> HDHomeRun: http://iptv:8080 | XMLTV: http://iptv:8080/epg.xml")
        step_n += 1
    if "beszel" in enabled_set:
        print(f"  {step_n}. Beszel (:8090) -> Add System -> Host/IP: /beszel_socket/beszel.sock (paste KEY/TOKEN into .env)")
        step_n += 1
    if "uptime-kuma" in enabled_set and not is_hardened:
        print(f"  {step_n}. Uptime Kuma (:3001) -> Create initial account, then Settings -> Security -> 'Disable Auth' for no-login LAN access")
        step_n += 1
    if "homeassistant" in enabled_set:
        print(f"  {step_n}. Guides (LAN) -> http://{host_ip}:8123/local/user-guide.html  |  /local/technical-guide.html")
        step_n += 1
    print(f"  {step_n}. Change apps anytime -> python3 setup.py --apps  (or python3 setup.py --web)")
    print("")


# -----------------------------------------------------------------------------
# Main interactive wizard
# -----------------------------------------------------------------------------
def run_wizard(configure_only: bool = False) -> int:
    os_name = platform.system()
    total_steps = 6 if configure_only else 7

    banner("Smart Home Box — Bespoke Setup Wizard")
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
        print(f"  {yellow('[warn]')} Docker Compose : Not found — run `sudo apt-get install -y docker-compose-v2` (or `bash linux/bootstrap.sh`)")

    if daemon_ok:
        print(f"  {green('[ok]')}   Docker Daemon  : {daemon_msg}")
    else:
        print(f"  {yellow('[warn]')} Docker Daemon  : {daemon_msg}")
        if os_name in ("Darwin", "Windows"):
            print(dim("         Start Docker Desktop before launching the stack."))
        else:
            print(dim("         Start Docker with: sudo systemctl enable --now docker.socket docker.service"))

    snap_warn = check_snap_docker_linux()
    if snap_warn:
        print(f"  {yellow('[warn]')} Snap Docker    : {snap_warn}")

    if check_port_53_linux():
        print(f"  {yellow('[warn]')} Port 53        : systemd-resolved stub listener detected on Linux (only matters if installing Pi-hole).")

    # -------------------------------------------------------------------------
    # Step 2: Bespoke Per-App Selection
    # -------------------------------------------------------------------------
    section(2, total_steps, "Choose Your Apps (100% Bespoke)")
    current_profiles = parse_profiles(existing_env_only.get("COMPOSE_PROFILES", "") if existing_env_only else existing.get("COMPOSE_PROFILES", ""))
    chosen_profiles = prompt_app_selection(current_profiles, ask_mode_choice=True)
    chosen_set = set(chosen_profiles)
    ram_est = estimate_ram_mb(chosen_profiles) / 1024.0
    print(green(f"\n  Selected {len(chosen_profiles)} app(s) (~{ram_est:.2f} GB est. idle RAM): {', '.join(chosen_profiles) or '(none)'}"))

    # -------------------------------------------------------------------------
    # Step 3: Access & Login Style (Simple / Internal-Only vs Hardened)
    # -------------------------------------------------------------------------
    section(3, total_steps, "Access & Login Simplicity (Internal-Only vs Hardened)")
    print(
        dim(
            "  Simple / Internal-Only (Recommended for a private home LAN with no port forwarding):\n"
            "    - Disables optional logins wherever an app supports it:\n"
            "      Paperless-ngx (auto-login), Stirling-PDF, FileBrowser, Dozzle, Zigbee2MQTT, Frigate (:5080)\n"
            "    - Uptime Kuma has a 1-click 'Disable Auth' toggle in its UI Settings.\n"
            "    - Apps that always require an account upstream (Home Assistant, Jellyfin, Portainer,\n"
            "      Pi-hole, NPM, Beszel, Immich, Vaultwarden) still keep their required login.\n\n"
            "  Hardened / Logins Everywhere:\n"
            "    - Requires logins/tokens on Paperless, Stirling-PDF, FileBrowser, Dozzle (bcrypt),\n"
            "      Zigbee2MQTT, and locks Frigate to authenticated HTTPS (:8971)."
        )
    )
    default_simple = (existing_env_only.get("AUTH_MODE") or existing.get("AUTH_MODE") or "simple").lower() != "hardened"
    want_simple = prompt_yes_no(
        "Use Simple / Internal-Only mode (disable optional logins wherever supported)?",
        default=default_simple,
    )
    auth_mode = "simple" if want_simple else "hardened"

    # -------------------------------------------------------------------------
    # Step 4: Essentials (Install Folder, Host IP, Universal Login & Hardware)
    # -------------------------------------------------------------------------
    section(4, total_steps, "Essentials — Install Folder, Host IP & Local Login")

    conflicts = check_port_conflicts(chosen_profiles, env=existing)
    if conflicts:
        print(yellow("  [warn] Detected busy host port(s) for selected non-running apps:"))
        for c in conflicts:
            print(yellow(f"         - Port {c['port']} ({c['name']}): {c['hint']}"))
        print("")

    detected_ip = detect_lan_ip()
    current_ip = existing.get("HOST_IP", "127.0.0.1")
    if detected_ip and current_ip not in ("", "127.0.0.1", detected_ip):
        print(yellow(f"  [warn] Saved HOST_IP in .env is {current_ip}, but this machine's active LAN IP is {detected_ip}."))
        suggested_ip = detected_ip
    else:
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

    install_dir = existing.get("INSTALL_DIR", ".")
    install_dir = normalize_env_path(
        prompt_text(
            "Base Install Folder for Docker data, media & photos (INSTALL_DIR)",
            default=install_dir,
            hint=f"Keep '.' to store inside this repo folder ({STACK_DIR}), or enter any drive/folder (e.g. /srv/homelab, /Volumes/SSD/homelab, D:\\Homelab).",
        ),
        ".",
    )
    if install_dir == ".":
        data_path = existing.get("DATA_PATH", "./data") if existing_env_only else "./data"
        media_path = existing.get("MEDIA_PATH", "./media") if existing_env_only else "./media"
        immich_upload_path = existing.get("IMMICH_UPLOAD_PATH", "./data/immich/library") if existing_env_only else "./data/immich/library"
    else:
        data_path = f"{install_dir}/data"
        media_path = f"{install_dir}/media"
        immich_upload_path = f"{install_dir}/photos"

    # Universal Local Admin Login (only prompted if at least one selected app uses env logins)
    use_shared_default = (
        str(existing_env_only.get("USE_SHARED_LOGIN", "")).lower() != "false"
        if existing_env_only and "USE_SHARED_LOGIN" in existing_env_only
        else (auth_mode == "simple")
    )
    use_shared_login = use_shared_default
    admin_email = existing.get("ADMIN_EMAIL") or existing.get("NPM_EMAIL") or f"admin@{existing.get('LOCAL_DOMAIN', 'home.lan')}"
    admin_user = existing.get("ADMIN_USER") or existing.get("PAPERLESS_ADMIN_USER") or "admin"
    admin_pw = existing.get("ADMIN_PASSWORD", "")

    pihole_pw = existing.get("PIHOLE_PASSWORD", "changeme-pihole-password")
    npm_email = existing.get("NPM_EMAIL", "admin@example.com")
    npm_pw = existing.get("NPM_PASSWORD", "changeme")

    needs_shared_prompt = bool(SHARED_LOGIN_PROFILES & chosen_set) and (
        auth_mode == "hardened" or bool({"pihole", "npm"} & chosen_set)
    )
    if needs_shared_prompt:
        print(dim("\n  Universal Local Login — reuse one email/username/password across Pi-hole, NPM, Paperless & Dozzle."))
        print(dim("  (Apps like Home Assistant, Jellyfin, Portainer & Immich still create their own account on 1st web visit.)"))
        use_shared_login = prompt_yes_no(
            "Use one shared Universal Local Login for supported apps?",
            default=use_shared_default,
        )
        if use_shared_login:
            if {"npm", "dozzle"} & chosen_set:
                admin_email = prompt_text(
                    "Universal Admin Email (ADMIN_EMAIL)",
                    default=admin_email,
                    hint="Used for Nginx Proxy Manager & Dozzle.",
                )
            if "paperless" in chosen_set:
                admin_user = prompt_text(
                    "Universal Admin Username (ADMIN_USER)",
                    default=admin_user,
                    hint="Used for Paperless-ngx.",
                )
            suggested_pw = admin_pw or (pihole_pw if pihole_pw != "changeme-pihole-password" else (npm_pw if npm_pw != "changeme" else ""))
            admin_pw = prompt_secret(
                "Universal Local Admin Password (ADMIN_PASSWORD)",
                default=suggested_pw or generate_password(16),
                hint="Shared across your selected supported apps (press Enter to keep/use generated, type your own, or type 'gen').",
                offer_generate=True,
            )
        else:
            if "pihole" in chosen_set:
                pihole_pw = prompt_secret(
                    "Pi-hole admin password (PIHOLE_PASSWORD)",
                    default=pihole_pw,
                    hint="Required for Pi-hole Web UI (:8053/admin). Type 'gen' for a random password.",
                    offer_generate=True,
                )
            if "npm" in chosen_set:
                npm_email = prompt_text("Nginx Proxy Manager admin email (NPM_EMAIL)", default=npm_email)
                npm_pw = prompt_secret(
                    "Nginx Proxy Manager admin password (NPM_PASSWORD)",
                    default=npm_pw,
                    hint="Auto-rotated on first boot. Type 'gen' for a random password.",
                    offer_generate=True,
                )

    # Essential hardware / networking toggles (only for apps that need them on 1st boot)
    current_ha_mode = existing_env_only.get("HA_NETWORK_MODE") or default_ha_network_mode()
    want_ha_host = current_ha_mode.lower() == "host"
    if "homeassistant" in chosen_set:
        ha_net_hint = (
            "Recommended on Linux: lets Home Assistant auto-discover LAN smart devices "
            "(mDNS, SSDP/UPnP, Matter, HomeKit, Sonos, Cast, Hue, Shelly, ESPHome)."
            if os_name == "Linux"
            else "Bridge mode is recommended on macOS/Windows Docker Desktop (Docker runs in a NAT VM)."
        )
        want_ha_host = prompt_yes_no(
            "Enable Home Assistant Host Networking (network_mode: host) for LAN device discovery?",
            default=want_ha_host,
            hint=ha_net_hint,
        )

    want_igpu = str(existing.get("ENABLE_LINUX_IGPU", "false")).lower() in ("true", "1", "yes")
    if ({"jellyfin", "frigate"} & chosen_set) and has_linux_igpu():
        want_igpu = prompt_yes_no(
            "Enable Linux GPU hardware acceleration (/dev/dri for Intel QuickSync / AMD VA-API)?",
            default=want_igpu or True,
            hint="Detected /dev/dri on this Linux host — speeds up Jellyfin transcoding & Frigate camera decode.",
        )

    zigbee_device = existing.get("ZIGBEE_DEVICE", "/dev/ttyACM0")
    if "zigbee" in chosen_set:
        zigbee_device = prompt_text(
            "Zigbee coordinator path or PoE address (ZIGBEE_DEVICE)",
            default=zigbee_device,
            hint="Linux USB dongle: /dev/ttyACM0 or /dev/ttyUSB0. PoE coordinator: tcp://192.168.1.50:6638.",
        )

    # -------------------------------------------------------------------------
    # Step 5: Optional Advanced & Post-Install Settings (safe defaults pre-filled!)
    # -------------------------------------------------------------------------
    section(5, total_steps, "Advanced & Post-Install Settings (Optional)")
    tz = existing.get("TZ") or detect_timezone()
    local_domain = existing.get("LOCAL_DOMAIN", "home.lan")
    ts_hostname = existing.get("TS_HOSTNAME", "smart-home-box")
    ts_authkey = existing.get("TS_AUTHKEY", "")
    lan_cidr = derive_lan_cidr(host_ip)
    existing_ts_routes = existing.get("TS_ROUTES", DOCKER_SUBNET)
    ts_routes = f"{DOCKER_SUBNET},{lan_cidr}" if (lan_cidr and existing_ts_routes == DOCKER_SUBNET) else (existing_ts_routes or DOCKER_SUBNET)
    ts_extra_args = existing.get("TS_EXTRA_ARGS", "")
    want_exit_node = "--advertise-exit-node" in ts_extra_args
    rd_relay_host = existing.get("RUSTDESK_RELAY_HOST", "")
    diun_schedule = existing.get("DIUN_SCHEDULE", "0 8 * * *")
    diun_discord = existing.get("DIUN_DISCORD_WEBHOOK", "")
    diun_ntfy_topic = existing.get("DIUN_NTFY_TOPIC", "")
    diun_ntfy_endpoint = existing.get("DIUN_NTFY_ENDPOINT", "https://ntfy.sh")
    beszel_key = existing.get("BESZEL_KEY", "")
    beszel_token = existing.get("BESZEL_TOKEN", "")
    vaultwarden_signups = str(existing.get("VAULTWARDEN_SIGNUPS", "true")).lower() != "false"
    mealie_allow_signup = str(existing.get("MEALIE_ALLOW_SIGNUP", "true")).lower() != "false"
    paperless_ocr_lang = existing.get("PAPERLESS_OCR_LANGUAGE", "eng")

    print(
        dim(
            f"  Smart defaults ready: TZ={tz}, Domain=*.{local_domain}, Data={data_path}"
            + (f", Media={media_path}" if (MEDIA_CONSUMERS & chosen_set) else "")
            + (f", Tailscale Routes={ts_routes}" if "tailscale" in chosen_set else "")
        )
    )
    want_advanced = prompt_yes_no(
        "Customize advanced / post-install settings (TZ, domain, separate drive paths, Tailscale key, Diun alerts, Beszel key, OCR, signup locks)?",
        default=False,
    )
    if want_advanced:
        tz = prompt_text(
            "Timezone (IANA format)",
            default=tz,
            hint="Example: America/Chicago, America/New_York, Europe/London",
        )
        if {"pihole", "npm", "rustdesk"} & chosen_set:
            local_domain = prompt_text(
                "Local domain suffix (LOCAL_DOMAIN)",
                default=local_domain,
                hint="Creates home.<domain>, ha.<domain>, etc.",
                validator=validate_domain,
            )
        data_path = normalize_env_path(
            prompt_text("Override Docker data folder (DATA_PATH)", default=data_path),
            "./data",
        )
        if MEDIA_CONSUMERS & chosen_set:
            media_path = normalize_env_path(
                prompt_text("Override Media folder (MEDIA_PATH)", default=media_path),
                "./media",
            )
        if "immich" in chosen_set:
            immich_upload_path = normalize_env_path(
                prompt_text("Override Immich photo library folder (IMMICH_UPLOAD_PATH)", default=immich_upload_path),
                f"{data_path}/immich/library",
            )
        if "tailscale" in chosen_set:
            ts_hostname = prompt_text("Tailscale device name (TS_HOSTNAME)", default=ts_hostname)
            ts_authkey = prompt_secret(
                "Tailscale Auth Key (optional, TS_AUTHKEY)",
                default=ts_authkey,
                hint="Create a reusable key at https://login.tailscale.com/admin/settings/keys (or leave blank for browser login).",
                allow_empty=True,
            )
            ts_routes = prompt_text(
                "Subnets to advertise over Tailscale (TS_ROUTES)",
                default=ts_routes,
                validator=validate_routes,
            )
            want_exit_node = prompt_yes_no("Advertise this box as a Tailscale Exit Node?", default=want_exit_node)
            extra_tokens = [t for t in ts_extra_args.split() if t != "--advertise-exit-node"]
            if want_exit_node:
                extra_tokens.append("--advertise-exit-node")
            ts_extra_args = " ".join(extra_tokens)
        if "rustdesk" in chosen_set:
            rd_relay_host = prompt_text(
                "RustDesk relay host (optional, RUSTDESK_RELAY_HOST)",
                default=rd_relay_host,
                hint=f"Leave blank to automatically use HOST_IP ({host_ip}).",
                allow_empty=True,
            )
        if "diun" in chosen_set:
            diun_schedule = prompt_text("Diun check schedule (cron, DIUN_SCHEDULE)", default=diun_schedule)
            diun_discord = prompt_secret("Diun Discord Webhook URL (optional)", default=diun_discord, allow_empty=True)
            diun_ntfy_topic = prompt_text("Diun ntfy.sh phone alert topic (optional)", default=diun_ntfy_topic, allow_empty=True)
            if diun_ntfy_topic:
                diun_ntfy_endpoint = prompt_text("Diun ntfy server URL", default=diun_ntfy_endpoint or "https://ntfy.sh")
        if "beszel" in chosen_set:
            beszel_key = prompt_text("Beszel Agent Public Key (optional on 1st boot)", default=beszel_key, allow_empty=True)
            if beszel_key:
                beszel_token = prompt_secret("Beszel Agent Token (optional)", default=beszel_token, allow_empty=True)
        if "paperless" in chosen_set:
            paperless_ocr_lang = prompt_text(
                "Paperless-ngx OCR language code(s) (PAPERLESS_OCR_LANGUAGE)",
                default=paperless_ocr_lang,
                hint="Tesseract 3-letter code(s), e.g. eng, deu, spa, fra, or eng+spa.",
            )
        if "vaultwarden" in chosen_set:
            vaultwarden_signups = prompt_yes_no("Allow new Vaultwarden account signups?", default=vaultwarden_signups)
        if "mealie" in chosen_set:
            mealie_allow_signup = prompt_yes_no("Allow new Mealie account signups?", default=mealie_allow_signup)

    # -------------------------------------------------------------------------
    # Step 6: Review & Write .env
    # -------------------------------------------------------------------------
    section(6, total_steps, "Review & Save Configuration")
    new_values = dict(existing)
    new_values.update(
        {
            "TZ": tz,
            "HOST_IP": host_ip,
            "LOCAL_DOMAIN": local_domain,
            "AUTH_MODE": auth_mode,
            "USE_SHARED_LOGIN": "true" if use_shared_login else "false",
            "ADMIN_EMAIL": admin_email,
            "ADMIN_USER": admin_user,
            "ADMIN_PASSWORD": admin_pw,
            "HA_NETWORK_MODE": "host" if want_ha_host else "bridge",
            "ENABLE_LINUX_IGPU": "true" if want_igpu else "false",
            "PIHOLE_PASSWORD": pihole_pw,
            "PIHOLE_UPSTREAM_DNS": existing.get("PIHOLE_UPSTREAM_DNS", "1.1.1.1;9.9.9.9"),
            "PIHOLE_DNSSEC": existing.get("PIHOLE_DNSSEC", "true"),
            "NPM_EMAIL": npm_email,
            "NPM_PASSWORD": npm_pw,
            "INSTALL_DIR": install_dir,
            "DATA_PATH": data_path,
            "MEDIA_PATH": media_path,
            "HOMEPAGE_ALLOWED_HOSTS": existing.get("HOMEPAGE_ALLOWED_HOSTS", "*"),
            "TS_HOSTNAME": ts_hostname,
            "TS_AUTHKEY": ts_authkey,
            "TS_ROUTES": ts_routes,
            "TS_EXTRA_ARGS": ts_extra_args,
            "RUSTDESK_RELAY_HOST": rd_relay_host,
            "BESZEL_KEY": beszel_key,
            "BESZEL_TOKEN": beszel_token,
            "IMMICH_UPLOAD_PATH": immich_upload_path,
            "VAULTWARDEN_SIGNUPS": "true" if vaultwarden_signups else "false",
            "MEALIE_ALLOW_SIGNUP": "true" if mealie_allow_signup else "false",
            "PAPERLESS_OCR_LANGUAGE": paperless_ocr_lang,
            "ZIGBEE_DEVICE": zigbee_device,
            "DIUN_SCHEDULE": diun_schedule,
            "DIUN_DISCORD_WEBHOOK": diun_discord,
            "DIUN_NTFY_ENDPOINT": diun_ntfy_endpoint,
            "DIUN_NTFY_TOPIC": diun_ntfy_topic,
            "COMPOSE_PROFILES": ",".join(chosen_profiles),
        }
    )
    resolve_compose_env(new_values, chosen_profiles)
    for note in apply_shared_login_env(new_values, chosen_profiles):
        print(green(f"  [auth] {note}"))
    secret_notes = apply_auth_mode_env(auth_mode, new_values, chosen_profiles)
    for note in secret_notes:
        print(green(f"  [auto] {note}"))

    print(f"  Selected Apps ({len(chosen_profiles):>2})   : {', '.join(chosen_profiles) if chosen_profiles else '(none)'}")
    print(f"  Est. Idle RAM       : ~{ram_est:.2f} GB")
    print(f"  Access / Login Mode : {auth_mode} ({'minimal/no optional logins' if auth_mode == 'simple' else 'logins everywhere'})")
    print(f"  Timezone / Host IP  : {new_values['TZ']} / {new_values['HOST_IP']}")
    print(f"  Docker Data Folder  : {new_values['DATA_PATH']} ({get_data_dir(new_values)})")
    if {"pihole", "npm", "rustdesk"} & chosen_set:
        print(f"  Local Domain        : *.{new_values['LOCAL_DOMAIN']}")
    if "homeassistant" in chosen_set:
        print(f"  Home Assistant Net  : {new_values['HA_NETWORK_MODE']} (upstream: {new_values['HA_UPSTREAM_HOST']}:8123)")
    if MEDIA_CONSUMERS & chosen_set:
        print(f"  Media Path          : {new_values['MEDIA_PATH']}")
    if "pihole" in chosen_set:
        print(f"  Pi-hole Password    : {mask_secret(new_values['PIHOLE_PASSWORD'])}")
    if "npm" in chosen_set:
        print(f"  NPM Login           : {new_values['NPM_EMAIL']} / {mask_secret(new_values['NPM_PASSWORD'])}")
    if "tailscale" in chosen_set:
        print(f"  Tailscale           : {new_values['TS_HOSTNAME']} | routes: {new_values['TS_ROUTES']} | exit node: {'on' if want_exit_node else 'off'}")
    if "rustdesk" in chosen_set:
        print(f"  RustDesk Relay Host : {new_values['RUSTDESK_RELAY_HOST'] or f'{host_ip} (via HOST_IP)'}")
    if "diun" in chosen_set:
        d_notifs = []
        if new_values["DIUN_DISCORD_WEBHOOK"]:
            d_notifs.append("Discord")
        if new_values["DIUN_NTFY_TOPIC"]:
            d_notifs.append(f"ntfy ({new_values['DIUN_NTFY_TOPIC']})")
        print(f"  Diun Alerts         : {new_values['DIUN_SCHEDULE']} | {', '.join(d_notifs) if d_notifs else 'logs only'}")
    if "immich" in chosen_set:
        print(f"  Immich Library      : {new_values['IMMICH_UPLOAD_PATH']}")
    if "zigbee" in chosen_set:
        print(f"  Zigbee Coordinator  : {new_values['ZIGBEE_DEVICE']} (serial: {new_values['ZIGBEE_SERIAL_PORT']})")
    if "paperless" in chosen_set:
        print(f"  Paperless OCR Lang  : {new_values['PAPERLESS_OCR_LANGUAGE']}")
    if "vaultwarden" in chosen_set:
        print(f"  Vaultwarden Signups : {'Allowed' if vaultwarden_signups else 'Locked'}")
    if "mealie" in chosen_set:
        print(f"  Mealie Signups      : {'Allowed' if mealie_allow_signup else 'Locked'}")
    if ({"jellyfin", "frigate"} & chosen_set) and new_values["ENABLE_LINUX_IGPU"] == "true":
        print("  Linux iGPU (/dev/dri): Enabled (docker-compose.igpu.yml)")
    print(f"  Compose Files       : {new_values['COMPOSE_FILE']}")
    print("")

    if not prompt_yes_no(f"Write configuration to {ENV_FILE.name}?", default=True):
        print(yellow("  Aborted without modifying .env."))
        return 0

    write_env_file(ENV_FILE, new_values)
    for note in ensure_app_directories(new_values, chosen_profiles, create_media=True):
        print(green(f"  [dir]  {note}"))
    for note in write_diun_env_file(new_values, chosen_profiles):
        print(green(f"  [auto] {note}"))
    print(green(f"  Saved {ENV_FILE}"))

    if configure_only:
        print(f"\nNext step: run {bold('python3 setup.py --connect-only')} after starting Docker, or run {bold('python3 setup.py')}.")
        return 0

    # -------------------------------------------------------------------------
    # Step 7: Launch & Wire Stack
    # -------------------------------------------------------------------------
    section(7, total_steps, "Launch Containers & Auto-Wire Stack")
    if not chosen_profiles:
        print(yellow("  No apps selected — nothing to launch. Run `python3 setup.py --apps` anytime."))
        return 0
    if not compose_cmd or not daemon_ok:
        print(yellow("  Docker is not ready right now — skipping container launch:"))
        if not compose_cmd:
            print(yellow("    - Missing `docker compose` v2 plugin. Fix on Ubuntu/Debian: sudo apt-get install -y docker-compose-v2 (or bash linux/bootstrap.sh)"))
        if not daemon_ok:
            print(yellow(f"    - Docker daemon: {daemon_msg}"))
        print("  Once fixed, run `./linux/homelab.sh start`, `./macos/homelab.sh start`, `.\\windows\\homelab.ps1 start`, or `python3 setup.py`.")
        return 0

    if not prompt_yes_no(f"Pull images and start your {len(chosen_profiles)} selected app(s) now?", default=True):
        print("\nRun `./linux/homelab.sh start`, `./macos/homelab.sh start`, `.\\windows\\homelab.ps1 start`, or `python3 setup.py` whenever you're ready.")
        return 0

    for note in ensure_dozzle_auth(new_values, chosen_profiles):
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
        auth_mode=auth_mode,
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

    env_backup = parse_env_file(ENV_EXAMPLE)
    env_backup.update(parse_env_file(ENV_FILE))
    data_dir = get_data_dir(env_backup)

    named_items = [
        (p, name)
        for p, name in (
            (ENV_FILE, ".env"),
            (STACK_DIR / "docker-compose.yml", "docker-compose.yml"),
            (HA_HOST_COMPOSE_FILE, HA_HOST_COMPOSE_FILE.name),
            (ZIGBEE_USB_COMPOSE_FILE, ZIGBEE_USB_COMPOSE_FILE.name),
            (IGPU_COMPOSE_FILE, IGPU_COMPOSE_FILE.name),
            (data_dir, "data"),
        )
        if p.exists()
    ]
    print(f"==> Creating backup archive: {archive_path}")
    with tarfile.open(archive_path, "w:gz") as tar:
        for item, arcname in named_items:
            tar.add(item, arcname=arcname, filter=_filter)
    if platform.system() != "Windows":
        try:
            os.chmod(archive_path, 0o600)
        except OSError:
            pass

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    print(green(f"  Backup complete ({size_mb:.2f} MB, chmod 600): {archive_path}"))
    print(dim("  Note: Contains .env secrets & private keys — store offline/encrypted."))
    return 0


def run_update(skip_backup: bool = False, skip_repo: bool = False, prune_images: bool = True) -> int:
    """Safe 1-step updater: safety backup -> optional git pull -> docker compose pull -> up -> prune."""
    banner("Smart Home Box — Safe Automatic Updater")

    env = parse_env_file(ENV_EXAMPLE)
    env.update(parse_env_file(ENV_FILE))
    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))

    if not ENV_FILE.is_file() or not enabled_profiles:
        print(yellow("  No configured apps found in .env yet. Run `python3 setup.py --web` or `python3 setup.py` first."))
        return 1

    compose_cmd = detect_compose_cmd()
    daemon_ok, daemon_msg = check_docker_daemon()
    if not compose_cmd or not daemon_ok:
        print(red(f"  ERROR: Docker is not ready ({daemon_msg}). Start Docker and try again."))
        return 1

    # 1. Safety backup before changing anything
    if not skip_backup:
        print(bold("\n[1/5] Creating safety backup before updating..."))
        run_backup()
    else:
        print(dim("\n[1/5] Skipping backup (--no-backup)."))

    # 2. Optional repo script/config update (only if clean git clone)
    print(bold("\n[2/5] Checking for homelab script updates..."))
    git_bin = shutil.which("git")
    if skip_repo or not git_bin or not (STACK_DIR / ".git").exists():
        print(dim("  Skipped (not a Git clone or --no-repo specified)."))
    else:
        status_res = subprocess.run(
            [git_bin, "status", "--porcelain"],
            cwd=str(STACK_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if status_res.returncode == 0 and not (status_res.stdout or "").strip():
            pull_res = subprocess.run(
                [git_bin, "pull", "--ff-only"],
                cwd=str(STACK_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            out = (pull_res.stdout or "").strip()
            if pull_res.returncode == 0:
                print(green(f"  {out or 'Repository is up to date.'}"))
            else:
                print(yellow(f"  Could not fast-forward repo (continuing with container updates): {out}"))
        else:
            print(dim("  Local edits detected — leaving repo files untouched and updating containers only."))

    # Re-sync derived config files & host directories for selected apps before pulling/starting
    env = parse_env_file(ENV_EXAMPLE)
    env.update(parse_env_file(ENV_FILE))
    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    resolve_compose_env(env, enabled_profiles)
    for note in apply_shared_login_env(env, enabled_profiles):
        print(green(f"  [auth] {note}"))
    for note in ensure_app_directories(env, enabled_profiles, create_media=True):
        print(green(f"  [dir]  {note}"))
    for note in write_diun_env_file(env, enabled_profiles):
        print(green(f"  [auto] {note}"))
    for note in ensure_dozzle_auth(env, enabled_profiles):
        print(green(f"  [sec]  {note}"))
    write_env_file(ENV_FILE, env)

    # 3. Pull latest Docker images for selected profiles
    print(bold(f"\n[3/5] Downloading latest images for your {len(enabled_profiles)} selected app(s)..."))
    pull_img = subprocess.run([*compose_cmd, "pull"], cwd=str(STACK_DIR), check=False)
    if pull_img.returncode != 0:
        print(red("  ERROR: `docker compose pull` failed. Check your internet connection and output above."))
        return pull_img.returncode

    # 4. Recreate only containers whose image changed
    print(bold("\n[4/5] Applying updates (only changed containers will restart)..."))
    up_res = subprocess.run([*compose_cmd, "up", "-d", "--remove-orphans"], cwd=str(STACK_DIR), check=False)
    if up_res.returncode != 0:
        print(red("  ERROR: `docker compose up -d` failed. Your pre-update backup is safe in ./backups/."))
        return up_res.returncode

    if "npm" in enabled_profiles:
        wire_nginx_proxy_manager(
            npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
            email=env.get("NPM_EMAIL", "admin@example.com"),
            password=env.get("NPM_PASSWORD", "changeme"),
            domain=env.get("LOCAL_DOMAIN", "home.lan"),
            enabled_profiles=enabled_profiles,
            ha_upstream_host=env.get("HA_UPSTREAM_HOST", "homeassistant"),
            auth_mode=(env.get("AUTH_MODE") or "simple").strip().lower(),
        )

    # 5. Clean up replaced dangling images so disk space stays tidy
    print(bold("\n[5/5] Cleaning up old unused container images..."))
    docker_bin = shutil.which("docker")
    if prune_images and docker_bin:
        prune_res = subprocess.run(
            [docker_bin, "image", "prune", "-f"],
            cwd=str(STACK_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        reclaimed = [ln for ln in (prune_res.stdout or "").splitlines() if "reclaimed" in ln.lower()]
        print(green(f"  {reclaimed[-1].strip() if reclaimed else 'Old unused images cleaned up.'}"))
    else:
        print(dim("  Skipped image cleanup."))

    print(green("\n==========================================================================="))
    print(green("  Update Complete! All selected apps are running the latest versions."))
    print(green("===========================================================================\n"))
    return 0


def run_apps_manager() -> int:
    """Interactive manager to customize which apps are installed (COMPOSE_PROFILES)."""
    banner("Smart Home Box — Bespoke App Manager")
    env = parse_env_file(ENV_EXAMPLE)
    env.update(parse_env_file(ENV_FILE))

    current_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    chosen_profiles = prompt_app_selection(current_profiles, ask_mode_choice=False)

    env["COMPOSE_PROFILES"] = ",".join(chosen_profiles)
    resolve_compose_env(env, chosen_profiles)
    for note in apply_shared_login_env(env, chosen_profiles):
        print(green(f"  [auth] {note}"))
    auth_mode = (env.get("AUTH_MODE") or "simple").strip().lower()
    for note in apply_auth_mode_env(auth_mode, env, chosen_profiles):
        print(green(f"  [auto] {note}"))

    ram_est = estimate_ram_mb(chosen_profiles) / 1024.0
    print(f"\n  Selected apps ({len(chosen_profiles)}, ~{ram_est:.2f} GB RAM): {', '.join(chosen_profiles) if chosen_profiles else '(none)'}")
    if not prompt_yes_no(f"Save COMPOSE_PROFILES to {ENV_FILE.name}?", default=True):
        print(yellow("  No changes saved."))
        return 0

    write_env_file(ENV_FILE, env)
    for note in ensure_app_directories(env, chosen_profiles, create_media=True):
        print(green(f"  [dir]  {note}"))
    for note in write_diun_env_file(env, chosen_profiles):
        print(green(f"  [auto] {note}"))
    print(green(f"  Updated {ENV_FILE}"))

    compose_cmd = detect_compose_cmd()
    daemon_ok, _ = check_docker_daemon()
    if compose_cmd and daemon_ok:
        if prompt_yes_no("Apply changes now (`docker compose up -d --remove-orphans` + wire proxies)?", default=True):
            for note in ensure_dozzle_auth(env, chosen_profiles):
                print(green(f"  [sec]  {note}"))
            write_env_file(ENV_FILE, env)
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
                auth_mode=auth_mode,
            )
            print_connection_summary(env)
    else:
        print(yellow("  Docker isn't running right now. Start Docker and run `docker compose up -d --remove-orphans` when ready."))
    return 0


def run_connect_only() -> int:
    env = parse_env_file(ENV_EXAMPLE)
    env.update(parse_env_file(ENV_FILE))
    enabled_profiles = parse_profiles(env.get("COMPOSE_PROFILES", ""))
    auth_mode = (env.get("AUTH_MODE") or "simple").strip().lower()
    ok = wire_nginx_proxy_manager(
        npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
        email=env.get("NPM_EMAIL", "admin@example.com"),
        password=env.get("NPM_PASSWORD", "changeme"),
        domain=env.get("LOCAL_DOMAIN", "home.lan"),
        enabled_profiles=enabled_profiles,
        ha_upstream_host=env.get("HA_UPSTREAM_HOST", "homeassistant"),
        auth_mode=auth_mode,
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
        help="Pick/toggle any apps (COMPOSE_PROFILES) on/off and optionally apply immediately.",
    )
    mode.add_argument(
        "--update",
        action="store_true",
        help="Safe 1-step update: backup -> git pull -> docker compose pull -> recreate -> prune old images.",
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
        help="Create a timestamped backup archive of .env, docker-compose.yml, and DATA_PATH in ./backups/.",
    )
    mode.add_argument(
        "--summary",
        action="store_true",
        help="Print a copyable cheat sheet of all enabled app URLs, paths, and login notes.",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip the automatic pre-update backup when using --update.",
    )
    parser.add_argument(
        "--no-repo",
        action="store_true",
        help="Skip `git pull` and only update Docker container images when using --update.",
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
        if args.update:
            return run_update(skip_backup=args.no_backup, skip_repo=args.no_repo)
        if args.connect_only:
            return run_connect_only()
        if args.backup:
            return run_backup()
        if args.summary:
            env = parse_env_file(ENV_EXAMPLE)
            env.update(parse_env_file(ENV_FILE))
            print(build_stack_summary_text(env, include_passwords=False))
            return 0
        return run_wizard(configure_only=args.configure_only)
    except KeyboardInterrupt:
        print(yellow("\n\nSetup cancelled by user."))
        return 130


if __name__ == "__main__":
    sys.exit(main())
