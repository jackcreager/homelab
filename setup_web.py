#!/usr/bin/env python3
"""
Smart Home Box — OS-Agnostic Local Web Setup Wizard
===================================================
Runs a local-only (127.0.0.1) web UI using only the Python 3 standard library.
Reuses all validation, .env, Docker Compose, NPM wiring, and backup logic from setup.py.

Usage:
  python3 setup.py --web
  python3 setup_web.py [--port 8765] [--no-browser]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import platform
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import setup

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def build_state() -> dict:
    env = setup.parse_env_file(setup.ENV_EXAMPLE)
    env_only = setup.parse_env_file(setup.ENV_FILE)
    env.update(env_only)
    ha_mode = env_only.get("HA_NETWORK_MODE") or setup.default_ha_network_mode()
    auth_mode = (env_only.get("AUTH_MODE") or env.get("AUTH_MODE") or "simple").strip().lower()
    if auth_mode not in ("simple", "hardened"):
        auth_mode = "simple"

    detected_ip = setup.detect_lan_ip()
    detected_cidr = setup.derive_lan_cidr(detected_ip) if detected_ip else None
    detected_tz = setup.detect_timezone()
    compose_cmd = setup.detect_compose_cmd()
    daemon_ok, daemon_msg = setup.check_docker_daemon()
    port53_warn = setup.check_port_53_linux()

    enabled_profiles = setup.parse_profiles(env.get("COMPOSE_PROFILES", ""))
    ts_ip, ts_login_url = setup.get_tailscale_status() if (daemon_ok and "tailscale" in enabled_profiles) else ("", "")
    rd_key = setup.read_rustdesk_pubkey(wait_seconds=1, values=env) if "rustdesk" in enabled_profiles else ""
    fb_pw = setup.get_filebrowser_initial_password() if (daemon_ok and "filebrowser" in enabled_profiles) else ""

    app_catalog = []
    for app in setup.APP_CATALOG:
        proxy_spec = app.get("proxy")
        app_catalog.append(
            {
                "profile": app["profile"],
                "name": app["name"],
                "category": app["category"],
                "desc": app["desc"],
                "ram": app["ram"],
                "ram_mb": app["ram_mb"],
                "containers": app["containers"],
                "enabled": app["profile"] in enabled_profiles,
                "subdomain": proxy_spec[0] if proxy_spec else "",
                "direct_tpl": app.get("direct_url", ""),
                "auth_simple": app.get("auth_simple", ""),
                "url": app.get("url", ""),
            }
        )

    return {
        "system": {
            "os": platform.system(),
            "arch": platform.machine(),
            "python": platform.python_version(),
            "stack_dir": str(setup.STACK_DIR),
            "data_dir_resolved": str(setup.get_data_dir(env)),
            "env_exists": setup.ENV_FILE.is_file(),
            "compose_cmd": " ".join(compose_cmd) if compose_cmd else "",
            "daemon_ok": daemon_ok,
            "daemon_msg": daemon_msg,
            "port53_warn": port53_warn,
            "snap_docker_warn": setup.check_snap_docker_linux(),
            "detected_ip": detected_ip or "",
            "detected_cidr": detected_cidr or "",
            "detected_tz": detected_tz,
            "has_linux_igpu": setup.has_linux_igpu(),
            "port_conflicts": setup.check_port_conflicts(env=env),
        },
        "env": {
            "TZ": env.get("TZ") or detected_tz,
            "HOST_IP": env.get("HOST_IP") or detected_ip or "127.0.0.1",
            "LOCAL_DOMAIN": env.get("LOCAL_DOMAIN") or "home.lan",
            "AUTH_MODE": auth_mode,
            "USE_SHARED_LOGIN": (
                str(env_only.get("USE_SHARED_LOGIN", "")).lower() != "false"
                if (env_only and "USE_SHARED_LOGIN" in env_only)
                else (auth_mode == "simple")
            ),
            "ADMIN_EMAIL": env.get("ADMIN_EMAIL") or env.get("NPM_EMAIL") or "admin@home.lan",
            "ADMIN_USER": env.get("ADMIN_USER") or env.get("PAPERLESS_ADMIN_USER") or "admin",
            "ADMIN_PASSWORD": env.get("ADMIN_PASSWORD") or "",
            "HA_NETWORK_MODE": ha_mode,
            "HA_HOST_NETWORK": ha_mode.lower() == "host",
            "ENABLE_LINUX_IGPU": str(env.get("ENABLE_LINUX_IGPU", "false")).lower() in ("true", "1", "yes"),
            "INSTALL_DIR": env.get("INSTALL_DIR") or ".",
            "DATA_PATH": env.get("DATA_PATH") or "./data",
            "MEDIA_PATH": env.get("MEDIA_PATH") or "./media",
            "PIHOLE_PASSWORD": env.get("PIHOLE_PASSWORD") or "changeme-pihole-password",
            "PIHOLE_UPSTREAM_DNS": env.get("PIHOLE_UPSTREAM_DNS") or "1.1.1.1;9.9.9.9",
            "PIHOLE_DNSSEC": env.get("PIHOLE_DNSSEC") or "true",
            "NPM_EMAIL": env.get("NPM_EMAIL") or "admin@example.com",
            "NPM_PASSWORD": env.get("NPM_PASSWORD") or "changeme",
            "TS_HOSTNAME": env.get("TS_HOSTNAME") or "smart-home-box",
            "TS_AUTHKEY": env.get("TS_AUTHKEY") or "",
            "TS_ROUTES": env.get("TS_ROUTES") or setup.DOCKER_SUBNET,
            "TS_EXIT_NODE": "--advertise-exit-node" in (env.get("TS_EXTRA_ARGS") or ""),
            "TS_EXTRA_ARGS": env.get("TS_EXTRA_ARGS") or "",
            "RUSTDESK_RELAY_HOST": env.get("RUSTDESK_RELAY_HOST") or "",
            "BESZEL_KEY": env.get("BESZEL_KEY") or "",
            "BESZEL_TOKEN": env.get("BESZEL_TOKEN") or "",
            "COMPOSE_PROFILES": ",".join(enabled_profiles),
            "IMMICH_UPLOAD_PATH": env.get("IMMICH_UPLOAD_PATH") or "./data/immich/library",
            "VAULTWARDEN_SIGNUPS": str(env.get("VAULTWARDEN_SIGNUPS", "true")).lower() != "false",
            "MEALIE_ALLOW_SIGNUP": str(env.get("MEALIE_ALLOW_SIGNUP", "true")).lower() != "false",
            "PAPERLESS_OCR_LANGUAGE": env.get("PAPERLESS_OCR_LANGUAGE") or "eng",
            "ZIGBEE_DEVICE": env.get("ZIGBEE_DEVICE") or "/dev/ttyACM0",
            "DIUN_SCHEDULE": env.get("DIUN_SCHEDULE") or "0 8 * * *",
            "DIUN_DISCORD_WEBHOOK": env.get("DIUN_DISCORD_WEBHOOK") or "",
            "DIUN_NTFY_ENDPOINT": env.get("DIUN_NTFY_ENDPOINT") or "https://ntfy.sh",
            "DIUN_NTFY_TOPIC": env.get("DIUN_NTFY_TOPIC") or "",
        },
        "categories": setup.APP_CATEGORIES,
        "presets": setup.APP_PRESETS,
        "optional_apps": app_catalog,
        "apps": app_catalog,
        "live": {
            "tailscale_ip": ts_ip,
            "tailscale_login_url": ts_login_url,
            "rustdesk_pubkey": rd_key,
            "filebrowser_pw": fb_pw,
        },
    }


def list_host_directories(raw_path: str = "") -> dict:
    """List subdirectories on the local host for the 127.0.0.1 Web UI folder picker."""
    cleaned = (raw_path or "").strip()
    if cleaned:
        norm = setup.normalize_env_path(cleaned, str(setup.STACK_DIR))
        target = Path(norm)
        if not target.is_absolute():
            target = setup.STACK_DIR / target
    else:
        target = setup.STACK_DIR

    def _safe_is_dir(p: Path) -> bool:
        try:
            return p.is_dir()
        except OSError:
            return False

    def _safe_exists(p: Path) -> bool:
        try:
            return p.exists()
        except OSError:
            return False

    # Walk up if the user typed a folder that doesn't exist yet
    probe = target
    while not _safe_exists(probe) and probe.parent != probe:
        probe = probe.parent
    if not _safe_is_dir(probe):
        probe = setup.STACK_DIR

    try:
        resolved = probe.resolve()
    except OSError:
        resolved = probe

    dirs: list[dict[str, str]] = []
    try:
        entries = sorted(resolved.iterdir(), key=lambda p: p.name.lower())
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if _safe_is_dir(entry):
                dirs.append({"name": entry.name, "path": str(entry).replace("\\", "/")})
    except OSError as exc:
        return {"ok": False, "error": f"Cannot read folder {resolved}: {exc}"}

    parent_path = str(resolved.parent).replace("\\", "/") if resolved.parent != resolved else ""

    roots: list[dict[str, str]] = [
        {"label": "Repo Folder", "path": str(setup.STACK_DIR).replace("\\", "/")},
        {"label": "Home", "path": str(Path.home()).replace("\\", "/")},
    ]
    if platform.system() == "Windows":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            if _safe_exists(Path(f"{letter}:/")):
                roots.append({"label": f"{letter}: Drive", "path": f"{letter}:/"})
    elif platform.system() == "Darwin":
        if _safe_is_dir(Path("/Volumes")):
            roots.append({"label": "Volumes", "path": "/Volumes"})
    else:
        for cand, lbl in (("/srv", "/srv"), ("/opt", "/opt"), ("/mnt", "/mnt"), ("/media", "/media")):
            if _safe_is_dir(Path(cand)):
                roots.append({"label": lbl, "path": cand})

    return {
        "ok": True,
        "current": str(resolved).replace("\\", "/"),
        "parent": parent_path,
        "dirs": dirs,
        "roots": roots,
    }


def _clean(payload: dict, key: str, default: str = "") -> str:
    return setup.sanitize_env_value(str(payload.get(key, default)))


def validate_and_save_payload(payload: dict) -> tuple[bool, list[str], dict[str, str], list[str]]:
    errors: list[str] = []

    raw_profiles = payload.get("PROFILES", [])
    if isinstance(raw_profiles, str):
        profiles = setup.parse_profiles(raw_profiles)
    elif isinstance(raw_profiles, list):
        profiles = setup.parse_profiles(",".join(str(x) for x in raw_profiles))
    else:
        profiles = []
    profile_set = set(profiles)

    auth_mode = _clean(payload, "AUTH_MODE", "simple").lower()
    if auth_mode not in ("simple", "hardened"):
        auth_mode = "simple"

    tz = _clean(payload, "TZ") or "America/Chicago"
    host_ip = _clean(payload, "HOST_IP") or "127.0.0.1"
    local_domain = _clean(payload, "LOCAL_DOMAIN") or "home.lan"
    install_dir = setup.normalize_env_path(_clean(payload, "INSTALL_DIR"), ".")
    if install_dir in ("", "./"):
        install_dir = "."
    unified_storage = bool(payload.get("UNIFIED_STORAGE", False))
    data_path = setup.normalize_env_path(_clean(payload, "DATA_PATH"), "./data")
    media_path = setup.normalize_env_path(_clean(payload, "MEDIA_PATH"), "./media")

    use_shared_login = bool(payload.get("USE_SHARED_LOGIN", False))
    admin_email = _clean(payload, "ADMIN_EMAIL") or "admin@home.lan"
    admin_user = _clean(payload, "ADMIN_USER") or "admin"
    admin_pw = _clean(payload, "ADMIN_PASSWORD")

    pihole_pw = _clean(payload, "PIHOLE_PASSWORD")
    pihole_upstreams = _clean(payload, "PIHOLE_UPSTREAM_DNS") or "1.1.1.1;9.9.9.9"
    pihole_dnssec = "true" if _clean(payload, "PIHOLE_DNSSEC", "true").lower() in ("true", "1", "yes") else "false"
    npm_email = _clean(payload, "NPM_EMAIL") or "admin@example.com"
    npm_pw = _clean(payload, "NPM_PASSWORD")
    ts_hostname = _clean(payload, "TS_HOSTNAME") or "smart-home-box"
    ts_authkey = _clean(payload, "TS_AUTHKEY")
    ts_routes = _clean(payload, "TS_ROUTES") or setup.DOCKER_SUBNET
    ts_exit_node = bool(payload.get("TS_EXIT_NODE", False))
    rd_relay = _clean(payload, "RUSTDESK_RELAY_HOST")
    create_media = bool(payload.get("CREATE_MEDIA_DIR", True))
    ha_host_network = bool(payload.get("HA_HOST_NETWORK", setup.default_ha_network_mode() == "host"))
    enable_linux_igpu = bool(payload.get("ENABLE_LINUX_IGPU", False))

    if use_shared_login and admin_pw:
        if "pihole" in profile_set:
            pihole_pw = admin_pw
        if "npm" in profile_set:
            npm_email = admin_email
            npm_pw = admin_pw

    ip_err = setup.validate_ipv4(host_ip)
    if ip_err:
        errors.append(f"Host IP: {ip_err}")

    dom_err = setup.validate_domain(local_domain)
    if dom_err:
        errors.append(f"Local Domain: {dom_err}")

    if "tailscale" in profile_set:
        routes_err = setup.validate_routes(ts_routes)
        if routes_err:
            errors.append(f"Tailscale Routes: {routes_err}")

    if use_shared_login and ({"pihole", "npm"} & profile_set) and not admin_pw:
        errors.append("Universal Admin Password cannot be empty when Pi-hole or Nginx Proxy Manager is selected.")
    else:
        if "pihole" in profile_set and not pihole_pw:
            errors.append("Pi-hole Password cannot be empty when Pi-hole is selected.")
        if "npm" in profile_set and not npm_pw:
            errors.append("Nginx Proxy Manager Password cannot be empty when NPM is selected.")

    if errors:
        return False, errors, {}, []

    values = setup.parse_env_file(setup.ENV_EXAMPLE)
    values.update(setup.parse_env_file(setup.ENV_FILE))

    # Preserve non-exit-node flags in TS_EXTRA_ARGS
    extra_tokens = [t for t in values.get("TS_EXTRA_ARGS", "").split() if t != "--advertise-exit-node"]
    if ts_exit_node:
        extra_tokens.append("--advertise-exit-node")

    values.update(
        {
            "TZ": tz,
            "HOST_IP": host_ip,
            "LOCAL_DOMAIN": local_domain,
            "AUTH_MODE": auth_mode,
            "USE_SHARED_LOGIN": "true" if use_shared_login else "false",
            "ADMIN_EMAIL": admin_email,
            "ADMIN_USER": admin_user,
            "ADMIN_PASSWORD": admin_pw,
            "HA_NETWORK_MODE": "host" if ha_host_network else "bridge",
            "ENABLE_LINUX_IGPU": "true" if enable_linux_igpu else "false",
            "INSTALL_DIR": install_dir,
            "DATA_PATH": data_path,
            "MEDIA_PATH": media_path,
            "PIHOLE_PASSWORD": pihole_pw or values.get("PIHOLE_PASSWORD", "changeme-pihole-password"),
            "PIHOLE_UPSTREAM_DNS": pihole_upstreams,
            "PIHOLE_DNSSEC": pihole_dnssec,
            "NPM_EMAIL": npm_email,
            "NPM_PASSWORD": npm_pw or values.get("NPM_PASSWORD", "changeme"),
            "TS_HOSTNAME": ts_hostname,
            "TS_AUTHKEY": ts_authkey,
            "TS_ROUTES": ts_routes,
            "TS_EXTRA_ARGS": " ".join(extra_tokens),
            "RUSTDESK_RELAY_HOST": rd_relay,
            "COMPOSE_PROFILES": ",".join(profiles),
        }
    )

    if unified_storage:
        setup.apply_install_dir_paths(values, install_dir, unified=True)
    elif payload.get("IMMICH_UPLOAD_PATH"):
        values["IMMICH_UPLOAD_PATH"] = setup.normalize_env_path(_clean(payload, "IMMICH_UPLOAD_PATH"), f"{data_path}/immich/library")

    if "BESZEL_KEY" in payload:
        values["BESZEL_KEY"] = _clean(payload, "BESZEL_KEY")
    if "BESZEL_TOKEN" in payload:
        values["BESZEL_TOKEN"] = _clean(payload, "BESZEL_TOKEN")
    if "VAULTWARDEN_SIGNUPS" in payload:
        values["VAULTWARDEN_SIGNUPS"] = (
            "true" if _clean(payload, "VAULTWARDEN_SIGNUPS").lower() in ("true", "1", "yes") else "false"
        )
    if "MEALIE_ALLOW_SIGNUP" in payload:
        values["MEALIE_ALLOW_SIGNUP"] = (
            "true" if _clean(payload, "MEALIE_ALLOW_SIGNUP").lower() in ("true", "1", "yes") else "false"
        )
    if payload.get("PAPERLESS_OCR_LANGUAGE"):
        values["PAPERLESS_OCR_LANGUAGE"] = _clean(payload, "PAPERLESS_OCR_LANGUAGE")
    if payload.get("ZIGBEE_DEVICE"):
        values["ZIGBEE_DEVICE"] = _clean(payload, "ZIGBEE_DEVICE")
    if payload.get("DIUN_SCHEDULE"):
        values["DIUN_SCHEDULE"] = _clean(payload, "DIUN_SCHEDULE")
    if "DIUN_DISCORD_WEBHOOK" in payload:
        values["DIUN_DISCORD_WEBHOOK"] = _clean(payload, "DIUN_DISCORD_WEBHOOK")
    if "DIUN_NTFY_ENDPOINT" in payload:
        values["DIUN_NTFY_ENDPOINT"] = _clean(payload, "DIUN_NTFY_ENDPOINT") or "https://ntfy.sh"
    if "DIUN_NTFY_TOPIC" in payload:
        values["DIUN_NTFY_TOPIC"] = _clean(payload, "DIUN_NTFY_TOPIC")

    setup.resolve_compose_env(values, profiles)
    notes = setup.apply_shared_login_env(values, profiles)
    notes.extend(setup.apply_auth_mode_env(auth_mode, values, profiles))
    notes.extend(setup.ensure_app_directories(values, profiles, create_media=create_media))
    notes.extend(setup.write_diun_env_file(values, profiles))

    setup.write_env_file(setup.ENV_FILE, values)
    notes.append(f"Saved {len(profiles)} selected app(s) ({auth_mode} mode) to {setup.ENV_FILE.name}")
    return True, [], values, notes


WEB_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Smart Home Box — Web Setup Wizard</title>
  <style>
    :root {
      --bg: #0f172a;
      --elev: #1e293b;
      --card: #162033;
      --code: #0b1120;
      --border: #334155;
      --soft: rgba(148, 163, 184, 0.16);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-soft: rgba(56, 189, 248, 0.15);
      --green: #34d399;
      --green-soft: rgba(52, 211, 153, 0.15);
      --amber: #fbbf24;
      --amber-soft: rgba(251, 191, 36, 0.15);
      --rose: #fb7185;
      --rose-soft: rgba(251, 113, 133, 0.15);
      --radius: 14px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }
    code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      background: var(--code);
      border: 1px solid var(--soft);
      padding: 0.1em 0.38em;
      border-radius: 6px;
      font-size: 0.86em;
    }

    .topbar {
      position: sticky;
      top: 0;
      z-index: 50;
      background: rgba(15, 23, 42, 0.9);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--soft);
    }
    .topbar-inner {
      max-width: 1120px;
      margin: 0 auto;
      padding: 0.75rem 1.25rem;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      flex-wrap: wrap;
    }
    .brand { display: flex; align-items: center; gap: 0.6rem; font-weight: 700; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--green); box-shadow: 0 0 0 4px var(--green-soft); }
    .top-actions { display: flex; gap: 0.5rem; flex-wrap: wrap; }

    .container { max-width: 1120px; margin: 0 auto; padding: 1.5rem 1.25rem 4rem; }

    .btn {
      display: inline-flex; align-items: center; gap: 0.35rem;
      padding: 0.48rem 0.9rem; border-radius: 9px; font-size: 0.86rem; font-weight: 600;
      border: 1px solid var(--border); background: var(--elev); color: var(--text);
      cursor: pointer; transition: all 0.15s ease;
    }
    .btn:hover:not(:disabled) { border-color: var(--accent); }
    .btn:disabled { opacity: 0.5; cursor: not-allowed; }
    .btn.primary { background: var(--accent); color: #0f172a; border-color: transparent; }
    .btn.primary:hover:not(:disabled) { opacity: 0.92; }
    .btn.success { background: var(--green); color: #0f172a; border-color: transparent; }
    .btn.danger { background: var(--rose-soft); color: var(--rose); border-color: rgba(251,113,133,0.4); }
    .btn.sm { padding: 0.3rem 0.62rem; font-size: 0.78rem; }

    .preflight {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 0.75rem;
      margin-bottom: 1.5rem;
    }
    .pf-card {
      background: var(--card);
      border: 1px solid var(--soft);
      border-radius: 12px;
      padding: 0.8rem 1rem;
      font-size: 0.85rem;
    }
    .pf-lbl { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); font-weight: 700; }
    .pf-val { margin-top: 0.2rem; font-weight: 600; }
    .ok { color: var(--green); }
    .warn { color: var(--amber); }

    .card {
      background: var(--card);
      border: 1px solid var(--soft);
      border-radius: var(--radius);
      padding: 1.35rem 1.45rem;
      margin-bottom: 1.25rem;
    }
    .card-head {
      display: flex; justify-content: space-between; align-items: baseline; gap: 0.75rem; flex-wrap: wrap;
      margin-bottom: 1rem;
      padding-bottom: 0.65rem;
      border-bottom: 1px solid var(--soft);
    }
    .card-head h2 { margin: 0; font-size: 1.12rem; }
    .card-head span { font-size: 0.83rem; color: var(--muted); }

    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 1rem; }
    .field { display: flex; flex-direction: column; gap: 0.3rem; }
    .field label { font-size: 0.82rem; font-weight: 600; color: #cbd5e1; }
    .field small { font-size: 0.76rem; color: var(--muted); }
    .input-row { display: flex; gap: 0.45rem; align-items: center; }
    input[type="text"], input[type="password"], input[type="email"] {
      width: 100%;
      background: var(--code);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 9px;
      padding: 0.52rem 0.75rem;
      font-size: 0.9rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
    input:focus { outline: 2px solid var(--accent-soft); border-color: var(--accent); }
    .check-row {
      display: flex; align-items: center; gap: 0.55rem; margin-top: 0.35rem; font-size: 0.86rem; color: #cbd5e1;
      cursor: pointer;
    }
    .check-row input { width: 16px; height: 16px; accent-color: var(--accent); cursor: pointer; }

    /* Optional Apps Grid */
    .ram-bar-wrap {
      background: var(--code);
      border: 1px solid var(--soft);
      border-radius: 10px;
      padding: 0.75rem 0.95rem;
      margin-bottom: 1rem;
      display: flex; justify-content: space-between; align-items: center; gap: 1rem; flex-wrap: wrap;
      font-size: 0.85rem;
    }
    .ram-meter { flex: 1 1 200px; height: 8px; background: var(--elev); border-radius: 999px; overflow: hidden; }
    .ram-fill { height: 100%; background: var(--green); transition: width 0.2s ease, background 0.2s ease; }

    .opt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(295px, 1fr)); gap: 0.8rem; }
    .opt-card {
      background: var(--code);
      border: 1px solid var(--soft);
      border-radius: 12px;
      padding: 0.9rem 1rem;
      cursor: pointer;
      transition: all 0.15s ease;
      display: flex; flex-direction: column; gap: 0.35rem;
    }
    .opt-card:hover { border-color: var(--border); }
    .opt-card.on { border-color: var(--accent); background: rgba(56, 189, 248, 0.08); }
    .opt-top { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; }
    .opt-name { font-weight: 700; font-size: 0.95rem; }
    .opt-pill {
      font-size: 0.7rem; font-weight: 700; padding: 0.15rem 0.5rem; border-radius: 999px;
      background: var(--elev); color: var(--muted); text-transform: uppercase;
    }
    .opt-card.on .opt-pill { background: var(--green-soft); color: var(--green); }
    .opt-desc { font-size: 0.8rem; color: var(--muted); }
    .cat-heading {
      grid-column: 1 / -1;
      font-size: 0.78rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--accent);
      margin-top: 0.45rem;
      padding-bottom: 0.2rem;
      border-bottom: 1px solid var(--soft);
    }
    .cat-heading:first-child { margin-top: 0; }
    .mode-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 0.8rem;
    }
    .mode-card {
      background: var(--elev);
      border: 1.5px solid var(--border);
      border-radius: 12px;
      padding: 0.9rem 1rem;
      cursor: pointer;
      transition: border-color 0.15s, background 0.15s;
    }
    .mode-card.active {
      border-color: var(--green);
      background: rgba(52, 211, 153, 0.08);
    }
    .mode-card h3 {
      margin: 0 0 0.3rem;
      font-size: 0.95rem;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
    }
    .mode-card p { margin: 0; font-size: 0.81rem; color: var(--muted); }
    .hidden { display: none !important; }
    .ram-tag { font-size: 0.72rem; font-weight: 600; color: var(--muted); }
    .ram-tag.heavy { color: var(--amber); }

    /* Action Bar & Log Output */
    .action-bar {
      position: sticky;
      bottom: 0.75rem;
      background: rgba(22, 32, 51, 0.96);
      backdrop-filter: blur(10px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 0.9rem 1.15rem;
      display: flex; justify-content: space-between; align-items: center; gap: 0.75rem; flex-wrap: wrap;
      box-shadow: 0 12px 30px rgba(0,0,0,0.45);
      margin-top: 1rem;
    }
    .status-msg { font-size: 0.86rem; font-weight: 600; }
    .action-btns { display: flex; gap: 0.55rem; flex-wrap: wrap; }

    .alert-box {
      border-radius: 10px; padding: 0.8rem 1rem; margin-bottom: 1rem; font-size: 0.86rem; display: none;
    }
    .alert-box.show { display: block; }
    .alert-box.error { background: var(--rose-soft); border: 1px solid rgba(251,113,133,0.45); color: #fecdd3; }
    .alert-box.ok { background: var(--green-soft); border: 1px solid rgba(52,211,153,0.45); color: #d1fae5; }

    pre.log-out {
      background: var(--code);
      border: 1px solid var(--soft);
      border-radius: 10px;
      padding: 0.9rem 1rem;
      font-size: 0.8rem;
      max-height: 320px;
      overflow: auto;
      white-space: pre-wrap;
      margin: 0.5rem 0 0;
      color: #cbd5e1;
    }

    .live-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 0.75rem; }
    .live-item {
      background: var(--code); border: 1px solid var(--soft); border-radius: 10px; padding: 0.75rem 0.9rem;
      font-size: 0.84rem;
    }
    .live-item .lbl { font-size: 0.72rem; text-transform: uppercase; color: var(--muted); font-weight: 700; }
    .live-item .val { margin-top: 0.2rem; font-weight: 600; word-break: break-all; }

    /* Folder Picker Modal */
    .modal-backdrop {
      position: fixed; inset: 0; z-index: 90;
      background: rgba(2, 6, 23, 0.76); backdrop-filter: blur(4px);
      display: none; align-items: center; justify-content: center; padding: 1rem;
    }
    .modal-backdrop.open { display: flex; }
    .modal-box {
      width: min(640px, 100%); max-height: 84vh;
      background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
      display: flex; flex-direction: column; overflow: hidden;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.6);
    }
    .modal-head {
      padding: 0.9rem 1.1rem; border-bottom: 1px solid var(--soft);
      display: flex; justify-content: space-between; align-items: center; gap: 0.75rem;
    }
    .modal-head h3 { margin: 0; font-size: 1rem; }
    .modal-body { padding: 0.9rem 1.1rem; display: flex; flex-direction: column; gap: 0.7rem; overflow: hidden; }
    .modal-roots { display: flex; gap: 0.4rem; flex-wrap: wrap; }
    .dir-list {
      border: 1px solid var(--soft); background: var(--code); border-radius: 10px;
      max-height: 280px; overflow-y: auto; padding: 0.3rem;
    }
    .dir-row {
      display: flex; align-items: center; gap: 0.5rem; width: 100%;
      background: transparent; border: none; color: var(--text); text-align: left;
      padding: 0.48rem 0.65rem; border-radius: 7px; cursor: pointer; font-size: 0.86rem;
    }
    .dir-row:hover { background: var(--accent-soft); }
    .modal-foot {
      padding: 0.85rem 1.1rem; border-top: 1px solid var(--soft);
      display: flex; justify-content: space-between; align-items: center; gap: 0.6rem; flex-wrap: wrap;
    }
    details.adv-details { padding: 0; }
    details.adv-details > summary {
      list-style: none; cursor: pointer; padding: 1.05rem 1.25rem;
      display: flex; justify-content: space-between; align-items: center; gap: 0.75rem; flex-wrap: wrap;
    }
    details.adv-details > summary::-webkit-details-marker { display: none; }
    details.adv-details > summary h2 { margin: 0; font-size: 1.02rem; }
    details.adv-details > summary span { font-size: 0.82rem; color: var(--muted); }
    details.adv-details .adv-inner {
      padding: 0 1.25rem 1.25rem; border-top: 1px solid var(--soft); padding-top: 1rem;
    }
    .port-warn {
      background: var(--amber-soft); border: 1px solid rgba(251, 191, 36, 0.45);
      border-radius: 10px; padding: 0.75rem 1rem; margin-bottom: 1rem; font-size: 0.84rem; color: #fef3c7;
    }
    .port-warn ul { margin: 0.35rem 0 0 1.2rem; padding: 0; }
    .subpanel {
      background: rgba(11, 17, 32, 0.55); border: 1px solid var(--soft); border-radius: 10px; padding: 0.9rem 1rem;
    }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <span class="dot"></span>
        <span>Smart Home Box &mdash; Web Setup Wizard</span>
      </div>
      <div class="top-actions">
        <a class="btn sm" href="/user-guide.html" target="_blank" rel="noopener">User Guide</a>
        <a class="btn sm" href="/technical-guide.html" target="_blank" rel="noopener">Technical Guide</a>
        <button class="btn sm" id="updateBtn" type="button">Update Apps</button>
        <button class="btn sm" id="backupBtn" type="button">Create Backup</button>
        <button class="btn sm danger" id="shutdownBtn" type="button">Stop Setup Server</button>
      </div>
    </div>
  </header>

  <main class="container">
    <div id="alertBox" class="alert-box" role="alert"></div>

    <!-- System Preflight -->
    <div class="preflight" id="preflightGrid"></div>
    <div id="portConflictBanner" class="port-warn hidden"></div>

    <!-- Section 1: Bespoke Per-App Selection -->
    <section class="card">
      <div class="card-head">
        <h2>1. Choose Your Apps (100% Bespoke &mdash; Pick Only What You Want)</h2>
        <div style="display:flex;gap:0.4rem;flex-wrap:wrap;">
          <button class="btn sm" id="presetNoneBtn" type="button">Clear All (0)</button>
          <button class="btn sm" id="presetStarterBtn" type="button">Starter</button>
          <button class="btn sm" id="presetMediaBtn" type="button">Media &amp; Home</button>
          <button class="btn sm" id="presetClassicBtn" type="button">Classic Stack</button>
          <button class="btn sm" id="presetAllBtn" type="button">Select All</button>
        </div>
      </div>
      <div class="ram-bar-wrap">
        <div>
          <strong>Selected: <span id="selectedCount">0</span> app(s) &bull; Estimated Idle RAM:</strong>
          <span id="ramText">~0.0 GB / 8.0 GB</span>
        </div>
        <div class="ram-meter"><div class="ram-fill" id="ramFill" style="width:0%;"></div></div>
      </div>
      <div class="opt-grid" id="optGrid"></div>
    </section>

    <!-- Section 2: Access & Login Simplicity -->
    <section class="card">
      <div class="card-head">
        <h2>2. Access &amp; Login Simplicity (Internal-Only vs Hardened)</h2>
        <span>Disable optional logins on a private home LAN, or enforce auth everywhere</span>
      </div>
      <div class="mode-grid">
        <div class="mode-card" id="modeSimpleCard" data-mode="simple">
          <h3><span>Simple / Internal-Only</span><span class="opt-pill" id="modeSimplePill">Recommended</span></h3>
          <p>
            Best for a private home LAN with zero router port forwarding. Disables optional logins on
            <strong>Paperless-ngx</strong> (auto-login), <strong>Stirling-PDF</strong>, <strong>FileBrowser</strong>,
            <strong>Dozzle</strong>, <strong>Zigbee2MQTT</strong>, and <strong>Frigate (:5080)</strong>.
            <em>Uptime Kuma</em> has a 1-click <strong>Disable Auth</strong> switch in its UI Settings.
            Apps that always require an account upstream (Home Assistant, Jellyfin, Portainer, Pi-hole, NPM, etc.) keep their login.
          </p>
        </div>
        <div class="mode-card" id="modeHardenedCard" data-mode="hardened">
          <h3><span>Hardened / Logins Everywhere</span><span class="opt-pill" id="modeHardenedPill">Strict Auth</span></h3>
          <p>
            Best for shared networks or extra defense in depth. Requires logins/tokens on
            <strong>Paperless-ngx</strong>, <strong>Stirling-PDF</strong>, <strong>FileBrowser</strong>,
            <strong>Dozzle</strong> (auto-provisioned bcrypt <code>users.yml</code>), <strong>Zigbee2MQTT</strong>,
            and locks <strong>Frigate</strong> to authenticated HTTPS (<code>:8971</code>).
          </p>
        </div>
      </div>
    </section>

    <!-- Section 3: Essentials (Install Folder, Host IP, Universal Login & Hardware) -->
    <section class="card">
      <div class="card-head">
        <h2>3. Essentials &mdash; Install Folder, Host IP &amp; Universal Login</h2>
        <span>Everything needed for first boot (safe defaults are pre-filled for everything else)</span>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="f_INSTALL_DIR">Base Install Folder (All Docker Data, Media &amp; Photos)</label>
          <div class="input-row">
            <input id="f_INSTALL_DIR" type="text" placeholder=". (inside repo folder)" />
            <button class="btn sm browse-dir" data-target="f_INSTALL_DIR" data-title="Choose Base Install Folder" type="button">Browse&hellip;</button>
            <button class="btn sm" id="resetInstallDirBtn" type="button">Repo Folder</button>
          </div>
          <label class="check-row"><input id="f_UNIFIED_STORAGE" type="checkbox" checked /> Keep Docker data, media &amp; photos together in this folder</label>
          <small id="installDirHint">Keep <code>.</code> to store inside the repo folder, or pick any folder / external SSD.</small>
        </div>
        <div class="field">
          <label for="f_HOST_IP">Smart Home Box IPv4 (HOST_IP)</label>
          <div class="input-row">
            <input id="f_HOST_IP" type="text" placeholder="192.168.1.50" />
            <button class="btn sm" id="useLanBtn" type="button" style="display:none;">Use LAN IP</button>
            <button class="btn sm" id="useLocalBtn" type="button">127.0.0.1</button>
          </div>
          <small id="hostIpHint">Use your static LAN IP for home + Tailscale access, or 127.0.0.1 for local testing.</small>
        </div>

        <!-- Universal Local Admin Login -->
        <div class="field subpanel" id="universalLoginBox" style="grid-column: 1 / -1;">
          <label style="color:var(--accent);font-weight:700;">Universal Local Admin Login</label>
          <label class="check-row">
            <input id="f_USE_SHARED_LOGIN" type="checkbox" checked />
            <span>Use one shared email / username / password across supported local apps (Pi-hole, NPM, Paperless, Dozzle)</span>
          </label>
          <div class="grid-2" id="sharedLoginFields" style="margin-top:0.5rem;">
            <div class="field" id="grpAdminEmail">
              <label for="f_ADMIN_EMAIL">Admin Email</label>
              <input id="f_ADMIN_EMAIL" type="email" placeholder="admin@home.lan" />
            </div>
            <div class="field" id="grpAdminUser">
              <label for="f_ADMIN_USER">Admin Username (Paperless)</label>
              <input id="f_ADMIN_USER" type="text" placeholder="admin" />
            </div>
            <div class="field" id="grpAdminPw" style="grid-column: 1 / -1;">
              <label for="f_ADMIN_PASSWORD">Universal Local Password</label>
              <div class="input-row">
                <input id="f_ADMIN_PASSWORD" type="password" placeholder="Enter one easy local password (or click Gen)" />
                <button class="btn sm toggle-pw" data-target="f_ADMIN_PASSWORD" type="button">Show</button>
                <button class="btn sm gen-pw" data-target="f_ADMIN_PASSWORD" type="button">Gen</button>
              </div>
            </div>
          </div>
          <small id="sharedLoginHint" style="margin-top:0.35rem;">Auto-applies to selected supported apps. Apps with their own onboarding (Home Assistant, Jellyfin, Portainer, Immich, Vaultwarden, Mealie) still ask you to create an account on first web visit.</small>
        </div>

        <div class="field" id="fieldHaHost" style="grid-column: 1 / -1;">
          <label>Home Assistant LAN Device Discovery</label>
          <label class="check-row">
            <input id="f_HA_HOST_NETWORK" type="checkbox" />
            <span>Enable <code>network_mode: host</code> via <code>docker-compose.ha-host.yml</code> (auto-wires NPM via <code>host.docker.internal:8123</code>)</span>
          </label>
          <small id="haNetHint">Lets Home Assistant auto-discover LAN smart devices (mDNS, SSDP/UPnP, Matter, HomeKit, Sonos, Cast, Shelly, Hue, ESPHome). Recommended ON for Linux; keep OFF on macOS/Windows Docker Desktop.</small>
        </div>
        <div class="field" id="fieldLinuxIgpu" style="grid-column: 1 / -1;">
          <label>Linux GPU Hardware Acceleration (Jellyfin / Frigate)</label>
          <label class="check-row">
            <input id="f_ENABLE_LINUX_IGPU" type="checkbox" />
            <span>Pass <code>/dev/dri</code> into Jellyfin &amp; Frigate via <code>docker-compose.igpu.yml</code> (Intel QuickSync / AMD VA-API)</span>
          </label>
          <small id="igpuHint">Greatly reduces CPU usage for video transcoding and camera decoding on Linux mini-PCs/NUCs.</small>
        </div>
        <div class="field" id="grpZigbeeDev" style="grid-column: 1 / -1;">
          <label for="f_ZIGBEE_DEVICE">Zigbee Coordinator (USB Path or PoE Address)</label>
          <input id="f_ZIGBEE_DEVICE" type="text" placeholder="/dev/ttyACM0 or tcp://192.168.1.50:6638" />
          <small>Linux USB sticks (<code>/dev/...</code>) auto-load <code>docker-compose.zigbee-usb.yml</code>; PoE coordinators (<code>tcp://...</code>) need no USB mount.</small>
        </div>
      </div>
    </section>

    <!-- Section 4: Collapsible Advanced & Post-Install Options -->
    <details class="card adv-details" id="secAdvanced">
      <summary>
        <h2>4. Advanced &amp; Post-Install Settings &#9662;</h2>
        <span id="advSummaryHint">Optional &mdash; click to customize Timezone, Domain, separate drive paths, per-app passwords, Tailscale, Diun alerts, Beszel key, OCR &amp; signup locks</span>
      </summary>
      <div class="adv-inner">
        <div class="grid-2" id="credGrid">
          <div class="field">
            <label for="f_TZ">Timezone (IANA)</label>
            <input id="f_TZ" type="text" placeholder="America/Chicago" />
            <small>Auto-detected from this machine; used for container logs &amp; schedules.</small>
          </div>
          <div class="field" id="fieldLocalDomain">
            <label for="f_LOCAL_DOMAIN">Local Domain Suffix (LOCAL_DOMAIN)</label>
            <input id="f_LOCAL_DOMAIN" type="text" placeholder="home.lan" />
            <small>Creates <code>home.&lt;domain&gt;</code>, <code>ha.&lt;domain&gt;</code>, <code>pdf.&lt;domain&gt;</code>, etc.</small>
          </div>
          <div class="field" id="fieldDataPath">
            <label for="f_DATA_PATH">Override Docker Data Folder (DATA_PATH)</label>
            <div class="input-row">
              <input id="f_DATA_PATH" type="text" placeholder="./data" />
              <button class="btn sm browse-dir" data-target="f_DATA_PATH" data-title="Choose Docker Data Folder" type="button">Browse&hellip;</button>
              <button class="btn sm" id="resetDataPathBtn" type="button">./data</button>
            </div>
            <small id="dataPathHint">All 24 apps store configs, databases &amp; keys here.</small>
          </div>
          <div class="field" id="fieldMediaPath">
            <label for="f_MEDIA_PATH">Override Media Folder (MEDIA_PATH)</label>
            <div class="input-row">
              <input id="f_MEDIA_PATH" type="text" placeholder="./media" />
              <button class="btn sm browse-dir" data-target="f_MEDIA_PATH" data-title="Choose Media Library Folder" type="button">Browse&hellip;</button>
            </div>
            <label class="check-row"><input id="f_CREATE_MEDIA_DIR" type="checkbox" checked /> Create folder automatically if missing</label>
          </div>
          <div class="field" id="grpImmichPath">
            <label for="f_IMMICH_UPLOAD_PATH">Override Immich Photo Library (IMMICH_UPLOAD_PATH)</label>
            <div class="input-row">
              <input id="f_IMMICH_UPLOAD_PATH" type="text" placeholder="./data/immich/library" />
              <button class="btn sm browse-dir" data-target="f_IMMICH_UPLOAD_PATH" data-title="Choose Immich Photo Library Folder" type="button">Browse&hellip;</button>
            </div>
            <small>Point to a separate drive/NAS (e.g. <code>/mnt/photos</code>) or leave synced with Base Install Folder.</small>
          </div>
          <div class="field" id="grpPiholePw">
            <label for="f_PIHOLE_PASSWORD">Pi-hole Admin Password (Individual Override)</label>
            <div class="input-row">
              <input id="f_PIHOLE_PASSWORD" type="password" />
              <button class="btn sm toggle-pw" data-target="f_PIHOLE_PASSWORD" type="button">Show</button>
              <button class="btn sm gen-pw" data-target="f_PIHOLE_PASSWORD" type="button">Gen</button>
            </div>
            <small>Shown when Universal Local Login is turned off.</small>
          </div>
          <div class="field" id="grpPiholeDns">
            <label for="f_PIHOLE_UPSTREAM_DNS">Pi-hole Upstream DNS</label>
            <input id="f_PIHOLE_UPSTREAM_DNS" type="text" placeholder="1.1.1.1;9.9.9.9" />
            <label class="check-row"><input id="f_PIHOLE_DNSSEC" type="checkbox" checked /> Enable DNSSEC validation</label>
          </div>
          <div class="field" id="grpNpmEmail">
            <label for="f_NPM_EMAIL">Nginx Proxy Manager Admin Email (Individual Override)</label>
            <input id="f_NPM_EMAIL" type="email" placeholder="you@example.com" />
            <small>Auto-rotated from <code>admin@example.com</code> on first boot.</small>
          </div>
          <div class="field" id="grpNpmPw">
            <label for="f_NPM_PASSWORD">Nginx Proxy Manager Admin Password (Individual Override)</label>
            <div class="input-row">
              <input id="f_NPM_PASSWORD" type="password" />
              <button class="btn sm toggle-pw" data-target="f_NPM_PASSWORD" type="button">Show</button>
              <button class="btn sm gen-pw" data-target="f_NPM_PASSWORD" type="button">Gen</button>
            </div>
            <small>Shown when Universal Local Login is turned off.</small>
          </div>
          <div class="field" id="grpTsHost">
            <label for="f_TS_HOSTNAME">Tailscale Device Name (TS_HOSTNAME)</label>
            <input id="f_TS_HOSTNAME" type="text" placeholder="smart-home-box" />
            <small>Name shown in your Tailscale Admin Console.</small>
          </div>
          <div class="field" id="grpTsKey">
            <label for="f_TS_AUTHKEY">Tailscale Reusable Auth Key (Optional)</label>
            <div class="input-row">
              <input id="f_TS_AUTHKEY" type="password" placeholder="tskey-auth-... (or leave blank)" />
              <button class="btn sm toggle-pw" data-target="f_TS_AUTHKEY" type="button">Show</button>
            </div>
            <small>Create at <a href="https://login.tailscale.com/admin/settings/keys" target="_blank" rel="noopener">Tailscale Admin &rarr; Keys</a>, or leave blank for browser login.</small>
          </div>
          <div class="field" id="grpTsRoutes">
            <label for="f_TS_ROUTES">Advertised Subnet Routes (TS_ROUTES)</label>
            <div class="input-row">
              <input id="f_TS_ROUTES" type="text" placeholder="172.30.0.0/24,192.168.1.0/24" />
              <button class="btn sm" id="autoRoutesBtn" type="button">Auto-Fill</button>
            </div>
            <label class="check-row"><input id="f_TS_EXIT_NODE" type="checkbox" /> Advertise Tailscale Exit Node (<code>--advertise-exit-node</code>)</label>
          </div>
          <div class="field" id="grpRustdesk">
            <label for="f_RUSTDESK_RELAY_HOST">RustDesk Relay Host (Optional)</label>
            <input id="f_RUSTDESK_RELAY_HOST" type="text" placeholder="Leave blank to use HOST_IP" />
            <small>Runs in strict encrypted-only mode (<code>-k _</code>) over LAN &amp; Tailscale.</small>
          </div>
          <div class="field" id="grpDiunSchedule">
            <label for="f_DIUN_SCHEDULE">Diun Update Check Schedule (Cron)</label>
            <input id="f_DIUN_SCHEDULE" type="text" placeholder="0 8 * * *" />
            <small>Checks selected container images for updates (default: daily at 8:00 AM; never auto-restarts).</small>
          </div>
          <div class="field" id="grpDiunDiscord">
            <label for="f_DIUN_DISCORD_WEBHOOK">Diun Discord Webhook URL (Optional)</label>
            <div class="input-row">
              <input id="f_DIUN_DISCORD_WEBHOOK" type="password" placeholder="https://discord.com/api/webhooks/..." />
              <button class="btn sm toggle-pw" data-target="f_DIUN_DISCORD_WEBHOOK" type="button">Show</button>
            </div>
            <small>Auto-wired into <code>diun.env</code> (no <code>docker-compose.yml</code> edits needed).</small>
          </div>
          <div class="field" id="grpDiunNtfy">
            <label for="f_DIUN_NTFY_TOPIC">Diun ntfy.sh Phone Alert Topic (Optional)</label>
            <input id="f_DIUN_NTFY_TOPIC" type="text" placeholder="my-homelab-updates-8472 (or leave blank)" />
            <small>Subscribe to this topic in the free ntfy phone app for push notifications.</small>
          </div>
          <div class="field" id="grpDiunNtfyUrl">
            <label for="f_DIUN_NTFY_ENDPOINT">Diun ntfy Server URL</label>
            <input id="f_DIUN_NTFY_ENDPOINT" type="text" placeholder="https://ntfy.sh" />
            <small>Default <code>https://ntfy.sh</code>, or your own self-hosted ntfy endpoint.</small>
          </div>
          <div class="field" id="grpBeszelKey">
            <label for="f_BESZEL_KEY">Beszel Agent Public Key (Post-Install)</label>
            <input id="f_BESZEL_KEY" type="text" placeholder="Paste after Add System in Beszel :8090" />
            <small>In Beszel (:8090) &rarr; <strong>Add System</strong> &rarr; Host/IP <code>/beszel_socket/beszel.sock</code>, then paste KEY here &amp; Save/Launch.</small>
          </div>
          <div class="field" id="grpBeszelToken">
            <label for="f_BESZEL_TOKEN">Beszel Agent Token (Post-Install)</label>
            <div class="input-row">
              <input id="f_BESZEL_TOKEN" type="password" placeholder="Paste Beszel token if shown" />
              <button class="btn sm toggle-pw" data-target="f_BESZEL_TOKEN" type="button">Show</button>
            </div>
            <small>Optional companion token shown alongside your Beszel public key.</small>
          </div>
          <div class="field" id="grpPaperlessLang">
            <label for="f_PAPERLESS_OCR_LANGUAGE">Paperless-ngx OCR Language(s)</label>
            <input id="f_PAPERLESS_OCR_LANGUAGE" type="text" placeholder="eng" />
            <small>3-letter Tesseract code(s), e.g. <code>eng</code>, <code>deu</code>, <code>spa</code>, <code>fra</code>, or <code>eng+spa</code>. Auto-creates <code>paperless/consume</code>.</small>
          </div>
          <div class="field" id="grpSignups">
            <label>Account Signup Locks (Post-Install)</label>
            <label class="check-row" id="rowVwSignups"><input id="f_VAULTWARDEN_SIGNUPS" type="checkbox" checked /> Allow new Vaultwarden account signups (uncheck after onboarding)</label>
            <label class="check-row" id="rowMealieSignups"><input id="f_MEALIE_ALLOW_SIGNUP" type="checkbox" checked /> Allow new Mealie account signups (uncheck after onboarding)</label>
          </div>
        </div>
      </div>
    </details>

    <!-- Live Status & Connection Details -->
    <section class="card" id="liveSection">
      <div class="card-head">
        <h2>Live Stack Status &amp; Connection Details</h2>
        <div style="display:flex;gap:0.45rem;flex-wrap:wrap;">
          <button class="btn sm" id="copySummaryBtn" type="button">Copy Cheat Sheet</button>
          <button class="btn sm" id="downloadSummaryBtn" type="button">Download Cheat Sheet (.txt)</button>
          <button class="btn sm" id="refreshBtn" type="button">Refresh Live Status</button>
        </div>
      </div>
      <div class="live-grid" id="liveGrid"></div>
      <div id="logContainer" style="display:none; margin-top: 0.9rem;">
        <strong style="font-size:0.82rem;color:var(--muted);">COMMAND OUTPUT</strong>
        <pre class="log-out" id="logOut"></pre>
      </div>
    </section>

    <!-- Sticky Action Bar -->
    <div class="action-bar">
      <div class="status-msg" id="statusMsg">Ready &mdash; bound locally to <code>127.0.0.1</code> only.</div>
      <div class="action-btns">
        <button class="btn" id="saveOnlyBtn" type="button">Save .env Only</button>
        <button class="btn" id="connectOnlyBtn" type="button">Wire Proxies Only</button>
        <button class="btn primary" id="launchBtn" type="button">Save, Launch &amp; Auto-Wire</button>
      </div>
    </div>
  </main>

  <!-- Local Host Folder Picker Modal -->
  <div class="modal-backdrop" id="dirModal" role="dialog" aria-modal="true" aria-labelledby="dirModalTitle">
    <div class="modal-box">
      <div class="modal-head">
        <h3 id="dirModalTitle">Choose Folder</h3>
        <button class="btn sm" id="dirCloseBtn" type="button">Close</button>
      </div>
      <div class="modal-body">
        <div class="modal-roots" id="dirRoots"></div>
        <div class="input-row">
          <input id="dirPathInput" type="text" placeholder="/path/to/folder" />
          <button class="btn sm" id="dirGoBtn" type="button">Open</button>
          <button class="btn sm" id="dirUpBtn" type="button">Up &uarr;</button>
        </div>
        <div class="dir-list" id="dirList"></div>
        <div class="input-row">
          <input id="dirNewName" type="text" placeholder="Create new subfolder (e.g. homelab-data)" />
          <button class="btn sm" id="dirMkdirBtn" type="button">+ New Folder</button>
        </div>
        <small id="dirModalMsg" style="color:var(--muted);"></small>
      </div>
      <div class="modal-foot">
        <small style="color:var(--muted);">Selected: <code id="dirSelectedPreview"></code></small>
        <button class="btn primary" id="dirUseBtn" type="button">Use This Folder</button>
      </div>
    </div>
  </div>

  <script>
    const CSRF_TOKEN = "__CSRF_TOKEN__";
    let STATE = null;
    const selectedProfiles = new Set();
    let currentAuthMode = "simple";
    const SOCKET_PROXY_CONSUMERS = new Set(["homepage", "uptime-kuma", "beszel", "dozzle", "diun"]);
    const MEDIA_CONSUMERS = new Set(["jellyfin", "filebrowser", "audiobookshelf"]);

    function escHtml(v) {
      return String(v ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function genSecret(len = 20) {
      const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
      const arr = new Uint32Array(len);
      crypto.getRandomValues(arr);
      return Array.from(arr, (n) => chars[n % chars.length]).join("");
    }

    function showAlert(kind, html) {
      const box = document.getElementById("alertBox");
      box.className = "alert-box show " + kind;
      box.innerHTML = html;
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    function clearAlert() {
      const box = document.getElementById("alertBox");
      box.className = "alert-box";
      box.innerHTML = "";
    }

    function setBusy(busy, msg) {
      ["saveOnlyBtn", "connectOnlyBtn", "launchBtn", "updateBtn", "backupBtn", "refreshBtn"].forEach((id) => {
        const el = document.getElementById(id);
        if (el) el.disabled = busy;
      });
      document.getElementById("statusMsg").innerHTML = msg;
    }

    async function api(path, body = null) {
      const opts = {
        method: body === null ? "GET" : "POST",
        headers: { "X-Setup-Token": CSRF_TOKEN },
      };
      if (body !== null) {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      const res = await fetch(path, opts);
      return await res.json();
    }

    function updateRamMeter() {
      let totalMb = 0;
      let needsProxy = false;
      if (STATE) {
        STATE.apps.forEach((app) => {
          if (selectedProfiles.has(app.profile)) {
            totalMb += app.ram_mb;
            if (SOCKET_PROXY_CONSUMERS.has(app.profile)) needsProxy = true;
          }
        });
      }
      if (needsProxy) totalMb += 15;
      const gb = (totalMb / 1024).toFixed(2);
      const pct = Math.min(100, Math.round((totalMb / 8192) * 100));
      const fill = document.getElementById("ramFill");
      fill.style.width = pct + "%";
      fill.style.background = totalMb > 5600 ? "var(--rose)" : totalMb > 4000 ? "var(--amber)" : "var(--green)";
      const note = totalMb === 0 ? " (pick apps below)" : totalMb > 5600 ? " (consider 16 GB RAM)" : totalMb > 4000 ? " (moderate on 8 GB)" : " (comfortable on 8 GB NUC)";
      document.getElementById("selectedCount").textContent = String(selectedProfiles.size);
      document.getElementById("ramText").textContent = `~${gb} GB / 8.0 GB${note}`;
    }

    function updateAuthModeUI() {
      const simpleCard = document.getElementById("modeSimpleCard");
      const hardCard = document.getElementById("modeHardenedCard");
      simpleCard.classList.toggle("active", currentAuthMode === "simple");
      hardCard.classList.toggle("active", currentAuthMode === "hardened");
      document.getElementById("modeSimplePill").textContent = currentAuthMode === "simple" ? "Selected" : "Simple";
      document.getElementById("modeHardenedPill").textContent = currentAuthMode === "hardened" ? "Selected" : "Hardened";
    }

    let portBannerDismissed = false;
    function updatePortConflictBanner() {
      const banner = document.getElementById("portConflictBanner");
      if (!banner || !STATE || !STATE.system) return;
      if (portBannerDismissed) {
        banner.classList.add("hidden");
        return;
      }
      const relevant = (STATE.system.port_conflicts || []).filter((c) => selectedProfiles.has(c.profile));
      if (!relevant.length) {
        banner.classList.add("hidden");
        banner.innerHTML = "";
        return;
      }
      const rows = relevant.map((c) => `<li><strong>Port ${c.port}</strong> (${escHtml(c.name)}): ${escHtml(c.hint)}</li>`).join("");
      banner.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;"><strong>Port Conflict Warning (for selected non-running apps):</strong><button class="btn sm" id="dismissPortWarnBtn" type="button">Dismiss</button></div><ul>${rows}</ul>`;
      banner.classList.remove("hidden");
      const dismissBtn = document.getElementById("dismissPortWarnBtn");
      if (dismissBtn) {
        dismissBtn.addEventListener("click", () => {
          portBannerDismissed = true;
          banner.classList.add("hidden");
        });
      }
    }

    function updateInstallDirPreview() {
      const base = (document.getElementById("f_INSTALL_DIR").value || ".").trim() || ".";
      const unified = document.getElementById("f_UNIFIED_STORAGE").checked;
      const hint = document.getElementById("installDirHint");
      const stackDir = (STATE && STATE.system && STATE.system.stack_dir) || ".";
      if (unified) {
        const dPath = base === "." ? "./data" : `${base}/data`;
        const mPath = base === "." ? "./media" : `${base}/media`;
        const pPath = base === "." ? "./data/immich/library" : `${base}/photos`;
        document.getElementById("f_DATA_PATH").value = dPath;
        document.getElementById("f_MEDIA_PATH").value = mPath;
        document.getElementById("f_IMMICH_UPLOAD_PATH").value = pPath;
        lastDataPath = dPath;
        if (hint) {
          hint.innerHTML = `Repo/Compose files: <code>${escHtml(stackDir)}</code>.<br>All container storage &rarr; Data: <code>${escHtml(dPath)}</code>, Media: <code>${escHtml(mPath)}</code>, Photos: <code>${escHtml(pPath)}</code>.`;
        }
      } else if (hint) {
        hint.innerHTML = `Repo/Compose files: <code>${escHtml(stackDir)}</code>. Using custom per-folder paths configured in Section 4 (Advanced).`;
      }
    }

    function updateConditionalSections() {
      const hasMedia = Array.from(MEDIA_CONSUMERS).some((p) => selectedProfiles.has(p));
      const hasHa = selectedProfiles.has("homeassistant");
      const hasDomain = selectedProfiles.has("pihole") || selectedProfiles.has("npm") || selectedProfiles.has("rustdesk");
      const hasPihole = selectedProfiles.has("pihole");
      const hasNpm = selectedProfiles.has("npm");
      const hasTs = selectedProfiles.has("tailscale");
      const hasRd = selectedProfiles.has("rustdesk");
      const hasDiun = selectedProfiles.has("diun");
      const hasBeszel = selectedProfiles.has("beszel");
      const hasImmich = selectedProfiles.has("immich");
      const hasZigbee = selectedProfiles.has("zigbee");
      const hasPaperless = selectedProfiles.has("paperless");
      const hasDozzle = selectedProfiles.has("dozzle");
      const hasVw = selectedProfiles.has("vaultwarden");
      const hasMealie = selectedProfiles.has("mealie");
      const showIgpu = (selectedProfiles.has("jellyfin") || selectedProfiles.has("frigate")) && STATE && STATE.system.os === "Linux";

      const sharedApps = [];
      if (hasPihole) sharedApps.push("Pi-hole");
      if (hasNpm) sharedApps.push("NPM");
      if (hasPaperless) sharedApps.push(currentAuthMode === "simple" ? "Paperless (auto-login)" : "Paperless");
      if (hasDozzle && currentAuthMode === "hardened") sharedApps.push("Dozzle");
      const showUniversal = sharedApps.length > 0;
      const useShared = document.getElementById("f_USE_SHARED_LOGIN").checked;

      document.getElementById("universalLoginBox").classList.toggle("hidden", !showUniversal);
      document.getElementById("sharedLoginFields").classList.toggle("hidden", !useShared);
      document.getElementById("grpAdminEmail").classList.toggle("hidden", !(hasNpm || (hasDozzle && currentAuthMode === "hardened")));
      document.getElementById("grpAdminUser").classList.toggle("hidden", !hasPaperless);
      const sharedHint = document.getElementById("sharedLoginHint");
      if (sharedHint && showUniversal) {
        sharedHint.innerHTML = useShared
          ? `Applies automatically to: <strong>${escHtml(sharedApps.join(", "))}</strong>. Apps with their own onboarding (Home Assistant, Jellyfin, Portainer, Immich, Vaultwarden, Mealie) still create their account on first web visit.`
          : `Universal login is OFF &mdash; set individual passwords for <strong>${escHtml(sharedApps.join(", "))}</strong> in Section 4 (Advanced) below.`;
      }

      document.getElementById("fieldMediaPath").classList.toggle("hidden", !hasMedia);
      document.getElementById("fieldHaHost").classList.toggle("hidden", !hasHa);
      document.getElementById("fieldLinuxIgpu").classList.toggle("hidden", !showIgpu);
      document.getElementById("fieldLocalDomain").classList.toggle("hidden", !hasDomain);

      // Individual password fields only shown when Universal Login is OFF
      document.getElementById("grpPiholePw").classList.toggle("hidden", !(hasPihole && !useShared));
      document.getElementById("grpPiholeDns").classList.toggle("hidden", !hasPihole);
      document.getElementById("grpNpmEmail").classList.toggle("hidden", !(hasNpm && !useShared));
      document.getElementById("grpNpmPw").classList.toggle("hidden", !(hasNpm && !useShared));
      document.getElementById("grpTsHost").classList.toggle("hidden", !hasTs);
      document.getElementById("grpTsKey").classList.toggle("hidden", !hasTs);
      document.getElementById("grpTsRoutes").classList.toggle("hidden", !hasTs);
      document.getElementById("grpRustdesk").classList.toggle("hidden", !hasRd);
      document.getElementById("grpDiunSchedule").classList.toggle("hidden", !hasDiun);
      document.getElementById("grpDiunDiscord").classList.toggle("hidden", !hasDiun);
      document.getElementById("grpDiunNtfy").classList.toggle("hidden", !hasDiun);
      document.getElementById("grpDiunNtfyUrl").classList.toggle("hidden", !hasDiun);
      document.getElementById("grpBeszelKey").classList.toggle("hidden", !hasBeszel);
      document.getElementById("grpBeszelToken").classList.toggle("hidden", !hasBeszel);
      document.getElementById("grpImmichPath").classList.toggle("hidden", !hasImmich);
      document.getElementById("grpZigbeeDev").classList.toggle("hidden", !hasZigbee);
      document.getElementById("grpPaperlessLang").classList.toggle("hidden", !hasPaperless);
      document.getElementById("rowVwSignups").classList.toggle("hidden", !hasVw);
      document.getElementById("rowMealieSignups").classList.toggle("hidden", !hasMealie);
      document.getElementById("grpSignups").classList.toggle("hidden", !(hasVw || hasMealie));

      document.getElementById("connectOnlyBtn").classList.toggle("hidden", !hasNpm);
      updatePortConflictBanner();
    }

    function renderOptionalApps() {
      const grid = document.getElementById("optGrid");
      grid.innerHTML = "";
      const domain = escHtml(document.getElementById("f_LOCAL_DOMAIN").value || "home.lan");
      const cats = STATE.categories || [];
      cats.forEach((cat) => {
        const heading = document.createElement("div");
        heading.className = "cat-heading";
        heading.textContent = cat;
        grid.appendChild(heading);

        STATE.apps.filter((a) => a.category === cat).forEach((app) => {
          const isOn = selectedProfiles.has(app.profile);
          const card = document.createElement("div");
          card.className = "opt-card" + (isOn ? " on" : "");
          const proxyBit = app.subdomain ? ` &bull; <code>${escHtml(app.subdomain)}.${domain}</code>` : "";
          const authBit = app.auth_simple ? `<div style="font-size:0.74rem;color:var(--text-soft, #cbd5e1);margin-top:0.2rem;">Simple mode: ${escHtml(app.auth_simple)}</div>` : "";
          card.innerHTML = `
            <div class="opt-top">
              <span class="opt-name">${escHtml(app.name)}</span>
              <span class="opt-pill">${isOn ? "Installed (ON)" : "OFF (0 MB)"}</span>
            </div>
            <div class="opt-desc">${escHtml(app.desc)}</div>
            ${authBit}
            <div class="ram-tag ${app.ram === "heavy" ? "heavy" : ""}"><code>${escHtml(app.profile)}</code>${proxyBit}${app.url ? ` &bull; <a href="${escHtml(app.url)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" style="color:var(--accent);text-decoration:none;font-weight:600;">About &#8599;</a>` : ""}</div>
          `;
          card.addEventListener("click", () => {
            if (selectedProfiles.has(app.profile)) selectedProfiles.delete(app.profile);
            else selectedProfiles.add(app.profile);
            renderOptionalApps();
            updateRamMeter();
            updateConditionalSections();
          });
          grid.appendChild(card);
        });
      });
    }

    function renderPreflight() {
      const s = STATE.system;
      const grid = document.getElementById("preflightGrid");
      grid.innerHTML = `
        <div class="pf-card">
          <div class="pf-lbl">Host OS &amp; Python</div>
          <div class="pf-val">${escHtml(s.os)} (${escHtml(s.arch)}) &bull; Python ${escHtml(s.python)}</div>
        </div>
        <div class="pf-card">
          <div class="pf-lbl">Docker Compose</div>
          <div class="pf-val ${s.compose_cmd ? "ok" : "warn"}">${escHtml(s.compose_cmd || "Not found in PATH")}</div>
        </div>
        <div class="pf-card">
          <div class="pf-lbl">Docker Daemon</div>
          <div class="pf-val ${s.daemon_ok ? "ok" : "warn"}">${s.daemon_ok ? "Running" : "Not responding"}</div>
        </div>
        <div class="pf-card">
          <div class="pf-lbl">Detected LAN IP</div>
          <div class="pf-val">${escHtml(s.detected_ip || "127.0.0.1")} ${s.detected_cidr ? "(" + escHtml(s.detected_cidr) + ")" : ""}</div>
        </div>
      `;
      const warnMsgs = [];
      if (s.snap_docker_warn) {
        warnMsgs.push("<strong>Snap Docker Conflict:</strong> " + escHtml(s.snap_docker_warn));
      }
      if (!s.compose_cmd) {
        warnMsgs.push("<strong>Missing Docker Compose v2:</strong> Run <code>bash linux/bootstrap.sh</code> (or <code>sudo apt-get install -y docker-compose-v2</code> on Ubuntu/Debian).");
      }
      if (!s.daemon_ok && s.daemon_msg) {
        warnMsgs.push("<strong>Docker Daemon:</strong> " + escHtml(s.daemon_msg));
      }
      if (s.port53_warn) {
        warnMsgs.push("<strong>Linux Port 53 Notice:</strong> <code>systemd-resolved</code> appears to be listening on port 53. If Pi-hole fails to start, disable <code>DNSStubListener=no</code> in <code>/etc/systemd/resolved.conf</code>.");
      }
      if (STATE.env.HOST_IP && s.detected_ip && STATE.env.HOST_IP !== "127.0.0.1" && STATE.env.HOST_IP !== s.detected_ip) {
        warnMsgs.push(`<strong>IP Changed:</strong> Saved <code>HOST_IP</code> is <code>${escHtml(STATE.env.HOST_IP)}</code>, but this machine's active LAN IP is <code>${escHtml(s.detected_ip)}</code>. Click <strong>${escHtml(s.detected_ip)}</strong> below to update.`);
      }
      if (warnMsgs.length) {
        showAlert("error", warnMsgs.join("<br>"));
      }
      if (s.detected_ip) {
        const btn = document.getElementById("useLanBtn");
        btn.style.display = "inline-flex";
        btn.textContent = s.detected_ip;
      }
      const haHint = document.getElementById("haNetHint");
      if (haHint) {
        if (s.os === "Linux") {
          haHint.innerHTML = "<strong style='color:var(--green)'>Linux detected (Recommended ON):</strong> Attaches Home Assistant directly to your LAN interface for mDNS/SSDP/Matter/HomeKit/Sonos/Cast discovery while keeping <code>ha.&lt;domain&gt;</code> working via <code>host.docker.internal:8123</code>.";
        } else {
          haHint.innerHTML = "<strong style='color:var(--amber)'>" + s.os + " Docker Desktop detected (Recommended OFF):</strong> Docker Desktop runs containers inside a NAT Linux VM, so host mode cannot receive physical LAN multicast. Keep bridge mode for local testing and enable host mode when deploying on Linux.";
        }
      }
    }

    function renderLive() {
      const host = escHtml(document.getElementById("f_HOST_IP").value.trim() || "127.0.0.1");
      const domain = escHtml(document.getElementById("f_LOCAL_DOMAIN").value.trim() || "home.lan");
      const l = STATE.live;
      const grid = document.getElementById("liveGrid");

      const safeTsUrl = /^https:\/\/login\.tailscale\.com\//.test(l.tailscale_login_url || "") ? escHtml(l.tailscale_login_url) : "";
      const tsVal = l.tailscale_ip
        ? `<span class="ok">${escHtml(l.tailscale_ip)}</span>`
        : safeTsUrl
          ? `<a href="${safeTsUrl}" target="_blank" rel="noopener">Click to Sign In to Tailscale</a>`
          : `<span class="warn">Not connected yet (launch stack first)</span>`;

      const rdVal = l.rustdesk_pubkey
        ? `<code>${escHtml(l.rustdesk_pubkey)}</code> <button class="btn sm" id="copyRdKeyBtn" type="button">Copy</button>`
        : `<span class="warn">Generated after first launch</span>`;

      const fbVal = l.filebrowser_pw
        ? `<code>admin</code> / <code>${escHtml(l.filebrowser_pw)}</code>`
        : `<span style="color:var(--muted)">Check <code>docker logs filebrowser</code> on first boot</span>`;

      grid.innerHTML = `
        <div class="live-item">
          <div class="lbl">Homepage Dashboard</div>
          <div class="val"><a href="http://${host}:3000" target="_blank" rel="noopener">http://${host}:3000</a></div>
          <div style="font-size:0.76rem;color:var(--muted)">Proxy: http://home.${domain}</div>
        </div>
        <div class="live-item">
          <div class="lbl">Network Guides</div>
          <div class="val"><a href="http://${host}:8123/local/user-guide.html" target="_blank" rel="noopener">User Guide</a> &bull; <a href="http://${host}:8123/local/technical-guide.html" target="_blank" rel="noopener">Technical Guide</a></div>
          <div style="font-size:0.76rem;color:var(--muted)">Also open locally via top bar</div>
        </div>
        <div class="live-item">
          <div class="lbl">Tailscale Status</div>
          <div class="val">${tsVal}</div>
        </div>
        <div class="live-item">
          <div class="lbl">RustDesk Public Key</div>
          <div class="val">${rdVal}</div>
        </div>
        <div class="live-item">
          <div class="lbl">FileBrowser First-Boot Login</div>
          <div class="val">${fbVal}</div>
        </div>
        <div class="live-item">
          <div class="lbl">Portainer Container Manager</div>
          <div class="val"><a href="https://${host}:9443" target="_blank" rel="noopener">https://${host}:9443</a></div>
          <div style="font-size:0.76rem;color:var(--muted)">Stop/start any enabled optional app with 1 click</div>
        </div>
      `;
      const copyBtn = document.getElementById("copyRdKeyBtn");
      if (copyBtn && l.rustdesk_pubkey) {
        copyBtn.addEventListener("click", () => {
          navigator.clipboard.writeText(l.rustdesk_pubkey);
          copyBtn.textContent = "Copied!";
          setTimeout(() => { copyBtn.textContent = "Copy"; }, 1200);
        });
      }
    }

    function collectPayload() {
      return {
        TZ: document.getElementById("f_TZ").value,
        HOST_IP: document.getElementById("f_HOST_IP").value,
        LOCAL_DOMAIN: document.getElementById("f_LOCAL_DOMAIN").value,
        AUTH_MODE: currentAuthMode,
        USE_SHARED_LOGIN: document.getElementById("f_USE_SHARED_LOGIN").checked,
        ADMIN_EMAIL: document.getElementById("f_ADMIN_EMAIL").value,
        ADMIN_USER: document.getElementById("f_ADMIN_USER").value,
        ADMIN_PASSWORD: document.getElementById("f_ADMIN_PASSWORD").value,
        HA_HOST_NETWORK: document.getElementById("f_HA_HOST_NETWORK").checked,
        ENABLE_LINUX_IGPU: document.getElementById("f_ENABLE_LINUX_IGPU").checked,
        INSTALL_DIR: document.getElementById("f_INSTALL_DIR").value,
        UNIFIED_STORAGE: document.getElementById("f_UNIFIED_STORAGE").checked,
        DATA_PATH: document.getElementById("f_DATA_PATH").value,
        MEDIA_PATH: document.getElementById("f_MEDIA_PATH").value,
        CREATE_MEDIA_DIR: document.getElementById("f_CREATE_MEDIA_DIR").checked,
        PIHOLE_PASSWORD: document.getElementById("f_PIHOLE_PASSWORD").value,
        PIHOLE_UPSTREAM_DNS: document.getElementById("f_PIHOLE_UPSTREAM_DNS").value,
        PIHOLE_DNSSEC: document.getElementById("f_PIHOLE_DNSSEC").checked,
        NPM_EMAIL: document.getElementById("f_NPM_EMAIL").value,
        NPM_PASSWORD: document.getElementById("f_NPM_PASSWORD").value,
        TS_HOSTNAME: document.getElementById("f_TS_HOSTNAME").value,
        TS_AUTHKEY: document.getElementById("f_TS_AUTHKEY").value,
        TS_ROUTES: document.getElementById("f_TS_ROUTES").value,
        TS_EXIT_NODE: document.getElementById("f_TS_EXIT_NODE").checked,
        RUSTDESK_RELAY_HOST: document.getElementById("f_RUSTDESK_RELAY_HOST").value,
        BESZEL_KEY: document.getElementById("f_BESZEL_KEY").value,
        BESZEL_TOKEN: document.getElementById("f_BESZEL_TOKEN").value,
        IMMICH_UPLOAD_PATH: document.getElementById("f_IMMICH_UPLOAD_PATH").value,
        ZIGBEE_DEVICE: document.getElementById("f_ZIGBEE_DEVICE").value,
        PAPERLESS_OCR_LANGUAGE: document.getElementById("f_PAPERLESS_OCR_LANGUAGE").value,
        VAULTWARDEN_SIGNUPS: document.getElementById("f_VAULTWARDEN_SIGNUPS").checked,
        MEALIE_ALLOW_SIGNUP: document.getElementById("f_MEALIE_ALLOW_SIGNUP").checked,
        DIUN_SCHEDULE: document.getElementById("f_DIUN_SCHEDULE").value,
        DIUN_DISCORD_WEBHOOK: document.getElementById("f_DIUN_DISCORD_WEBHOOK").value,
        DIUN_NTFY_TOPIC: document.getElementById("f_DIUN_NTFY_TOPIC").value,
        DIUN_NTFY_ENDPOINT: document.getElementById("f_DIUN_NTFY_ENDPOINT").value,
        PROFILES: Array.from(selectedProfiles),
      };
    }

    function hydrateForm(state) {
      STATE = state;
      const e = state.env;
      ["TZ","HOST_IP","LOCAL_DOMAIN","INSTALL_DIR","DATA_PATH","MEDIA_PATH","ADMIN_EMAIL","ADMIN_USER","ADMIN_PASSWORD","PIHOLE_PASSWORD","PIHOLE_UPSTREAM_DNS","NPM_EMAIL","NPM_PASSWORD","TS_HOSTNAME","TS_AUTHKEY","TS_ROUTES","RUSTDESK_RELAY_HOST","BESZEL_KEY","BESZEL_TOKEN","IMMICH_UPLOAD_PATH","ZIGBEE_DEVICE","PAPERLESS_OCR_LANGUAGE","DIUN_SCHEDULE","DIUN_DISCORD_WEBHOOK","DIUN_NTFY_TOPIC","DIUN_NTFY_ENDPOINT"].forEach((k) => {
        const el = document.getElementById("f_" + k);
        if (el) el.value = e[k] || "";
      });
      // Detect whether storage paths match the unified base folder layout
      const baseDir = (e.INSTALL_DIR || ".").trim() || ".";
      const expData = baseDir === "." ? "./data" : `${baseDir}/data`;
      const expMedia = baseDir === "." ? "./media" : `${baseDir}/media`;
      const expPhotos = baseDir === "." ? "./data/immich/library" : `${baseDir}/photos`;
      const isUnified = (e.DATA_PATH || "./data") === expData && (e.MEDIA_PATH || "./media") === expMedia && (e.IMMICH_UPLOAD_PATH || "./data/immich/library") === expPhotos;
      document.getElementById("f_UNIFIED_STORAGE").checked = isUnified;
      document.getElementById("f_USE_SHARED_LOGIN").checked = !!e.USE_SHARED_LOGIN;

      const dataHint = document.getElementById("dataPathHint");
      lastDataPath = e.DATA_PATH || "./data";
      if (dataHint && state.system) {
        dataHint.innerHTML = `Resolved Docker data path: <code>${escHtml(state.system.data_dir_resolved)}</code>. Starter configs are auto-copied on first run without overwriting.`;
      }
      updateInstallDirPreview();
      document.getElementById("f_PIHOLE_DNSSEC").checked = String(e.PIHOLE_DNSSEC).toLowerCase() !== "false";
      document.getElementById("f_TS_EXIT_NODE").checked = !!e.TS_EXIT_NODE;
      document.getElementById("f_HA_HOST_NETWORK").checked = !!e.HA_HOST_NETWORK;
      document.getElementById("f_ENABLE_LINUX_IGPU").checked = !!e.ENABLE_LINUX_IGPU;
      document.getElementById("f_VAULTWARDEN_SIGNUPS").checked = !!e.VAULTWARDEN_SIGNUPS;
      document.getElementById("f_MEALIE_ALLOW_SIGNUP").checked = !!e.MEALIE_ALLOW_SIGNUP;
      currentAuthMode = e.AUTH_MODE === "hardened" ? "hardened" : "simple";

      selectedProfiles.clear();
      (state.apps || []).forEach((a) => { if (a.enabled) selectedProfiles.add(a.profile); });

      renderPreflight();
      updateAuthModeUI();
      renderOptionalApps();
      updateRamMeter();
      updateConditionalSections();
      renderLive();
    }

    function showLog(text) {
      if (!text) return;
      document.getElementById("logContainer").style.display = "block";
      document.getElementById("logOut").textContent = text;
    }

    async function loadState() {
      const data = await api("/api/state");
      hydrateForm(data);
    }

    document.querySelectorAll(".toggle-pw").forEach((btn) => {
      btn.addEventListener("click", () => {
        const inp = document.getElementById(btn.dataset.target);
        inp.type = inp.type === "password" ? "text" : "password";
        btn.textContent = inp.type === "password" ? "Show" : "Hide";
      });
    });

    document.querySelectorAll(".gen-pw").forEach((btn) => {
      btn.addEventListener("click", () => {
        const inp = document.getElementById(btn.dataset.target);
        inp.value = genSecret(20);
        inp.type = "text";
      });
    });

    document.getElementById("useLanBtn").addEventListener("click", () => {
      if (STATE && STATE.system.detected_ip) {
        document.getElementById("f_HOST_IP").value = STATE.system.detected_ip;
        renderLive();
      }
    });
    document.getElementById("useLocalBtn").addEventListener("click", () => {
      document.getElementById("f_HOST_IP").value = "127.0.0.1";
      renderLive();
    });
    document.getElementById("autoRoutesBtn").addEventListener("click", () => {
      const ip = document.getElementById("f_HOST_IP").value.trim();
      const parts = ip.split(".");
      if (parts.length === 4 && parts[0] !== "127") {
        document.getElementById("f_TS_ROUTES").value = `172.30.0.0/24,${parts[0]}.${parts[1]}.${parts[2]}.0/24`;
      } else {
        document.getElementById("f_TS_ROUTES").value = "172.30.0.0/24";
      }
    });
    document.getElementById("f_LOCAL_DOMAIN").addEventListener("input", () => {
      renderOptionalApps();
      renderLive();
    });
    document.getElementById("f_HOST_IP").addEventListener("input", renderLive);

    // Sync default Immich library path when DATA_PATH changes (unless user customized Immich path)
    let lastDataPath = "./data";
    function syncImmichWithDataPath(newDataPath) {
      const immEl = document.getElementById("f_IMMICH_UPLOAD_PATH");
      if (!immEl) return;
      const cur = (immEl.value || "").trim();
      const prevDefault = `${lastDataPath}/immich/library`;
      if (!cur || cur === "./data/immich/library" || cur === prevDefault) {
        immEl.value = `${newDataPath || "./data"}/immich/library`;
      }
      lastDataPath = newDataPath || "./data";
    }
    document.getElementById("f_DATA_PATH").addEventListener("change", (ev) => {
      document.getElementById("f_UNIFIED_STORAGE").checked = false;
      syncImmichWithDataPath(ev.target.value.trim());
      updateInstallDirPreview();
    });
    document.getElementById("f_MEDIA_PATH").addEventListener("change", () => {
      document.getElementById("f_UNIFIED_STORAGE").checked = false;
      updateInstallDirPreview();
    });
    document.getElementById("f_IMMICH_UPLOAD_PATH").addEventListener("change", () => {
      document.getElementById("f_UNIFIED_STORAGE").checked = false;
      updateInstallDirPreview();
    });
    document.getElementById("f_INSTALL_DIR").addEventListener("change", updateInstallDirPreview);
    document.getElementById("f_UNIFIED_STORAGE").addEventListener("change", updateInstallDirPreview);
    document.getElementById("resetInstallDirBtn").addEventListener("click", () => {
      document.getElementById("f_INSTALL_DIR").value = ".";
      document.getElementById("f_UNIFIED_STORAGE").checked = true;
      updateInstallDirPreview();
    });
    document.getElementById("f_USE_SHARED_LOGIN").addEventListener("change", () => {
      updateConditionalSections();
      if (!document.getElementById("f_USE_SHARED_LOGIN").checked) {
        document.getElementById("secAdvanced").open = true;
      }
    });
    document.getElementById("resetDataPathBtn").addEventListener("click", () => {
      document.getElementById("f_UNIFIED_STORAGE").checked = false;
      document.getElementById("f_DATA_PATH").value = "./data";
      syncImmichWithDataPath("./data");
      updateInstallDirPreview();
    });

    // Local Host Folder Picker Modal
    let activeDirTarget = null;
    let activeDirCurrent = "";
    let activeDirParent = "";

    async function loadDirBrowser(targetPath) {
      const msg = document.getElementById("dirModalMsg");
      msg.textContent = "Loading folders...";
      try {
        const data = await api("/api/list-dirs", { path: targetPath || "" });
        if (!data.ok) {
          msg.textContent = data.error || "Could not open folder.";
          return;
        }
        activeDirCurrent = data.current;
        activeDirParent = data.parent || "";
        document.getElementById("dirPathInput").value = activeDirCurrent;
        document.getElementById("dirSelectedPreview").textContent = activeDirCurrent;
        document.getElementById("dirUpBtn").disabled = !activeDirParent;

        const rootsEl = document.getElementById("dirRoots");
        rootsEl.innerHTML = "";
        (data.roots || []).forEach((r) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "btn sm";
          b.textContent = r.label;
          b.addEventListener("click", () => loadDirBrowser(r.path));
          rootsEl.appendChild(b);
        });

        const listEl = document.getElementById("dirList");
        listEl.innerHTML = "";
        if (!data.dirs || data.dirs.length === 0) {
          listEl.innerHTML = '<div style="padding:0.6rem;color:var(--muted);font-size:0.84rem;">No subfolders here &mdash; click "Use This Folder" or create a new subfolder below.</div>';
        } else {
          data.dirs.forEach((d) => {
            const row = document.createElement("button");
            row.type = "button";
            row.className = "dir-row";
            row.innerHTML = `<span>&#128193;</span><span>${escHtml(d.name)}</span>`;
            row.addEventListener("click", () => loadDirBrowser(d.path));
            listEl.appendChild(row);
          });
        }
        msg.textContent = "";
      } catch (err) {
        msg.textContent = String(err);
      }
    }

    function openDirModal(inputId, title) {
      activeDirTarget = inputId;
      document.getElementById("dirModalTitle").textContent = title || "Choose Folder";
      document.getElementById("dirNewName").value = "";
      document.getElementById("dirModal").classList.add("open");
      const currentVal = document.getElementById(inputId).value.trim();
      loadDirBrowser(currentVal);
    }
    function closeDirModal() {
      document.getElementById("dirModal").classList.remove("open");
      activeDirTarget = null;
    }

    document.querySelectorAll(".browse-dir").forEach((btn) => {
      btn.addEventListener("click", () => openDirModal(btn.dataset.target, btn.dataset.title));
    });
    document.getElementById("dirCloseBtn").addEventListener("click", closeDirModal);
    document.getElementById("dirModal").addEventListener("click", (ev) => {
      if (ev.target.id === "dirModal") closeDirModal();
    });
    document.getElementById("dirGoBtn").addEventListener("click", () => {
      loadDirBrowser(document.getElementById("dirPathInput").value.trim());
    });
    document.getElementById("dirPathInput").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        loadDirBrowser(ev.target.value.trim());
      }
    });
    document.getElementById("dirUpBtn").addEventListener("click", () => {
      if (activeDirParent) loadDirBrowser(activeDirParent);
    });
    document.getElementById("dirMkdirBtn").addEventListener("click", async () => {
      const name = document.getElementById("dirNewName").value.trim();
      const msg = document.getElementById("dirModalMsg");
      if (!name) { msg.textContent = "Enter a new folder name first."; return; }
      const res = await api("/api/mkdir", { parent: activeDirCurrent, name });
      if (res.ok && res.path) {
        document.getElementById("dirNewName").value = "";
        await loadDirBrowser(res.path);
      } else {
        msg.textContent = res.error || "Failed to create folder.";
      }
    });
    document.getElementById("dirUseBtn").addEventListener("click", () => {
      if (activeDirTarget && activeDirCurrent) {
        document.getElementById(activeDirTarget).value = activeDirCurrent;
        if (activeDirTarget === "f_INSTALL_DIR") {
          document.getElementById("f_UNIFIED_STORAGE").checked = true;
          updateInstallDirPreview();
        } else if (activeDirTarget === "f_DATA_PATH") {
          document.getElementById("f_UNIFIED_STORAGE").checked = false;
          syncImmichWithDataPath(activeDirCurrent);
          updateInstallDirPreview();
        } else if (activeDirTarget === "f_MEDIA_PATH" || activeDirTarget === "f_IMMICH_UPLOAD_PATH") {
          document.getElementById("f_UNIFIED_STORAGE").checked = false;
          updateInstallDirPreview();
        }
      }
      closeDirModal();
    });

    async function fetchCheatSheetText() {
      const res = await api("/api/summary", { include_passwords: true });
      if (!res.ok) throw new Error(res.error || "Could not generate cheat sheet.");
      return res.summary || "";
    }
    document.getElementById("copySummaryBtn").addEventListener("click", async () => {
      try {
        const text = await fetchCheatSheetText();
        await navigator.clipboard.writeText(text);
        const btn = document.getElementById("copySummaryBtn");
        btn.textContent = "Copied!";
        setTimeout(() => { btn.textContent = "Copy Cheat Sheet"; }, 1600);
      } catch (err) {
        showAlert("error", escHtml(err));
      }
    });
    document.getElementById("downloadSummaryBtn").addEventListener("click", async () => {
      try {
        const text = await fetchCheatSheetText();
        const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "smart-home-box-summary.txt";
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      } catch (err) {
        showAlert("error", escHtml(err));
      }
    });

    function applyPreset(name) {
      selectedProfiles.clear();
      const list = (STATE && STATE.presets && STATE.presets[name]) || [];
      list.forEach((p) => selectedProfiles.add(p));
      renderOptionalApps();
      updateRamMeter();
      updateConditionalSections();
    }
    document.getElementById("presetNoneBtn").addEventListener("click", () => applyPreset("none"));
    document.getElementById("presetStarterBtn").addEventListener("click", () => applyPreset("starter"));
    document.getElementById("presetMediaBtn").addEventListener("click", () => applyPreset("media"));
    document.getElementById("presetClassicBtn").addEventListener("click", () => applyPreset("classic"));
    document.getElementById("presetAllBtn").addEventListener("click", () => applyPreset("all"));

    document.getElementById("modeSimpleCard").addEventListener("click", () => {
      currentAuthMode = "simple";
      updateAuthModeUI();
      updateConditionalSections();
    });
    document.getElementById("modeHardenedCard").addEventListener("click", () => {
      currentAuthMode = "hardened";
      updateAuthModeUI();
      updateConditionalSections();
    });

    document.getElementById("saveOnlyBtn").addEventListener("click", async () => {
      clearAlert();
      setBusy(true, "Saving .env...");
      try {
        const res = await api("/api/save", collectPayload());
        if (!res.ok) {
          showAlert("error", "<strong>Validation failed:</strong><br>" + res.errors.join("<br>"));
        } else {
          showAlert("ok", "<strong>Saved!</strong><br>" + res.notes.join("<br>"));
          await loadState();
        }
      } finally {
        setBusy(false, "Configuration saved.");
      }
    });

    document.getElementById("launchBtn").addEventListener("click", async () => {
      clearAlert();
      setBusy(true, "Saving .env, pulling/starting Docker containers, and wiring Nginx Proxy Manager (this can take 1-3 min on first run)...");
      try {
        const res = await api("/api/launch", collectPayload());
        showLog(res.log || "");
        if (!res.ok) {
          showAlert("error", "<strong>Launch error:</strong><br>" + (res.errors || [res.error || "Unknown error"]).join("<br>"));
        } else {
          showAlert("ok", "<strong>Stack Launched &amp; Auto-Wired!</strong><br>" + (res.notes || []).join("<br>"));
          await loadState();
        }
      } finally {
        setBusy(false, "Finished launch &amp; wiring.");
      }
    });

    document.getElementById("connectOnlyBtn").addEventListener("click", async () => {
      clearAlert();
      setBusy(true, "Rotating default NPM credentials (if needed) and wiring reverse proxy hosts...");
      try {
        const res = await api("/api/connect", {});
        showLog(res.log || "");
        if (!res.ok) showAlert("error", "<strong>Wiring failed:</strong> Check output log below.");
        else {
          showAlert("ok", "<strong>Nginx Proxy Manager wired!</strong> Live status refreshed.");
          await loadState();
        }
      } finally {
        setBusy(false, "Proxy wiring complete.");
      }
    });

    document.getElementById("updateBtn").addEventListener("click", async () => {
      if (!confirm("Create a safety backup, pull the latest Docker images for your selected apps, restart updated containers, and clean up old images?")) return;
      clearAlert();
      setBusy(true, "Backing up, pulling latest images, and updating containers (this may take 1-3 minutes)...");
      try {
        const res = await api("/api/update", {});
        showLog(res.log || "");
        if (!res.ok) showAlert("error", "<strong>Update failed:</strong> " + escHtml(res.error || "Check output log below. Your backup is safe in ./backups/."));
        else {
          showAlert("ok", "<strong>All Apps Updated!</strong> Safety backup saved in <code>./backups/</code> and old images cleaned up.");
          await loadState();
        }
      } finally {
        setBusy(false, "Update finished.");
      }
    });

    document.getElementById("backupBtn").addEventListener("click", async () => {
      clearAlert();
      setBusy(true, "Creating backup archive...");
      try {
        const res = await api("/api/backup", {});
        showLog(res.log || "");
        if (res.ok) showAlert("ok", "<strong>Backup created!</strong> See output log below for file path.");
        else showAlert("error", "<strong>Backup failed:</strong> " + (res.error || "Unknown error"));
      } finally {
        setBusy(false, "Backup complete.");
      }
    });

    document.getElementById("refreshBtn").addEventListener("click", async () => {
      setBusy(true, "Refreshing live status...");
      try { await loadState(); } finally { setBusy(false, "Live status refreshed."); }
    });

    document.getElementById("shutdownBtn").addEventListener("click", async () => {
      if (!confirm("Stop the local Web Setup Server? (Your Docker containers keep running.)")) return;
      try { await api("/api/shutdown", {}); } catch (_) {}
      document.body.innerHTML = `<div style="max-width:560px;margin:5rem auto;padding:2rem;background:#162033;border:1px solid #334155;border-radius:14px;text-align:center;">
        <h2>Setup Server Stopped</h2>
        <p style="color:#94a3b8;">Your Smart Home Box containers continue running in the background. You can close this tab or re-run <code>python3 setup.py --web</code> anytime.</p>
      </div>`;
    });

    loadState();
  </script>
</body>
</html>
"""


def make_handler(csrf_token: str, server_ref: list[ThreadingHTTPServer], bound_host: str = "127.0.0.1"):
    rendered_html = WEB_HTML.replace("__CSRF_TOKEN__", csrf_token).encode("utf-8")
    allowed_hosts = {"127.0.0.1", "localhost", "::1", "[::1]"}
    if bound_host and bound_host != "0.0.0.0":
        allowed_hosts.add(bound_host.lower())

    class SetupWebHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            # Keep terminal output clean; only log errors
            pass

        def _check_host(self) -> bool:
            if bound_host == "0.0.0.0":
                return True
            raw_host = (self.headers.get("Host") or "").strip().lower()
            if not raw_host:
                return False
            # Strip port while preserving IPv6 brackets
            if raw_host.startswith("["):
                host_only = raw_host.split("]", 1)[0] + "]"
            else:
                host_only = raw_host.split(":", 1)[0]
            if host_only not in allowed_hosts:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid Host header."})
                return False
            return True

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, obj: dict) -> None:
            self._send_bytes(status, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

        def _check_token(self) -> bool:
            if self.headers.get("X-Setup-Token") != csrf_token:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid session token."})
                return False
            return True

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            if not self._check_host():
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", rendered_html)
                return
            if path in ("/user-guide.html", "/technical-guide.html"):
                guide = setup.STACK_DIR / path.lstrip("/")
                if guide.is_file():
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", guide.read_bytes())
                else:
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", f"{guide.name} not found".encode("utf-8"))
                return
            if path == "/api/state":
                if not self._check_token():
                    return
                self._send_json(HTTPStatus.OK, build_state())
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not Found")

        def do_POST(self) -> None:
            if not self._check_host() or not self._check_token():
                return
            path = self.path.split("?", 1)[0]
            try:
                payload = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON: {exc}"})
                return

            if path == "/api/list-dirs":
                self._send_json(HTTPStatus.OK, list_host_directories(str(payload.get("path", ""))))
                return

            if path == "/api/mkdir":
                parent_raw = str(payload.get("parent", "")).strip()
                folder_name = str(payload.get("name", "")).strip()
                if not folder_name or "/" in folder_name or "\\" in folder_name or folder_name in (".", ".."):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Folder name must be a single folder name (no slashes or '..')."})
                    return
                parent_dir = Path(setup.normalize_env_path(parent_raw, str(setup.STACK_DIR)))
                if not parent_dir.is_absolute():
                    parent_dir = setup.STACK_DIR / parent_dir
                try:
                    new_dir = parent_dir / folder_name
                    new_dir.mkdir(parents=True, exist_ok=True)
                    self._send_json(HTTPStatus.OK, {"ok": True, "path": str(new_dir.resolve()).replace("\\", "/")})
                except OSError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Could not create folder: {exc}"})
                return

            if path == "/api/summary":
                env = setup.parse_env_file(setup.ENV_EXAMPLE)
                env.update(setup.parse_env_file(setup.ENV_FILE))
                text = setup.build_stack_summary_text(env, include_passwords=bool(payload.get("include_passwords", True)))
                self._send_json(HTTPStatus.OK, {"ok": True, "summary": text})
                return

            if path == "/api/save":
                ok, errors, _, notes = validate_and_save_payload(payload)
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok, "errors": errors, "notes": notes})
                return

            if path == "/api/launch":
                ok, errors, values, notes = validate_and_save_payload(payload)
                if not ok:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "errors": errors})
                    return

                compose_cmd = setup.detect_compose_cmd()
                daemon_ok, daemon_msg = setup.check_docker_daemon()
                if not compose_cmd or not daemon_ok:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "errors": [f"Docker is not ready: {daemon_msg}"], "notes": notes},
                    )
                    return

                enabled = setup.parse_profiles(values.get("COMPOSE_PROFILES", ""))
                if not enabled:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "errors": ["Select at least one app before launching."], "notes": notes},
                    )
                    return

                buf = io.StringIO()
                dozzle_notes = setup.ensure_dozzle_auth(values, enabled)
                notes.extend(dozzle_notes)
                setup.write_env_file(setup.ENV_FILE, values)
                res = subprocess.run(
                    [*compose_cmd, "up", "-d", "--remove-orphans"],
                    cwd=str(setup.STACK_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                )
                buf.write(res.stdout or "")
                if res.returncode != 0:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {
                            "ok": False,
                            "errors": [f"`{' '.join(compose_cmd)} up -d` exited with code {res.returncode}"],
                            "log": strip_ansi(buf.getvalue()),
                        },
                    )
                    return

                with contextlib.redirect_stdout(buf):
                    npm_ok = setup.wire_nginx_proxy_manager(
                        npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
                        email=values["NPM_EMAIL"],
                        password=values["NPM_PASSWORD"],
                        domain=values["LOCAL_DOMAIN"],
                        enabled_profiles=enabled,
                        ha_upstream_host=values.get("HA_UPSTREAM_HOST", "homeassistant"),
                        auth_mode=values.get("AUTH_MODE", "simple"),
                    )
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": npm_ok, "notes": notes, "log": strip_ansi(buf.getvalue())},
                )
                return

            if path == "/api/connect":
                env = setup.parse_env_file(setup.ENV_EXAMPLE)
                env.update(setup.parse_env_file(setup.ENV_FILE))
                enabled = setup.parse_profiles(env.get("COMPOSE_PROFILES", ""))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    ok = setup.wire_nginx_proxy_manager(
                        npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
                        email=env.get("NPM_EMAIL", "admin@example.com"),
                        password=env.get("NPM_PASSWORD", "changeme"),
                        domain=env.get("LOCAL_DOMAIN", "home.lan"),
                        enabled_profiles=enabled,
                        ha_upstream_host=env.get("HA_UPSTREAM_HOST", "homeassistant"),
                        auth_mode=env.get("AUTH_MODE", "simple"),
                    )
                self._send_json(HTTPStatus.OK, {"ok": ok, "log": strip_ansi(buf.getvalue())})
                return

            if path == "/api/update":
                buf = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buf):
                        rc = setup.run_update(skip_backup=bool(payload.get("skip_backup", False)))
                    self._send_json(HTTPStatus.OK, {"ok": rc == 0, "log": strip_ansi(buf.getvalue())})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc), "log": strip_ansi(buf.getvalue())})
                return

            if path == "/api/backup":
                buf = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buf):
                        rc = setup.run_backup()
                    self._send_json(HTTPStatus.OK, {"ok": rc == 0, "log": strip_ansi(buf.getvalue())})
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return

            if path == "/api/shutdown":
                self._send_json(HTTPStatus.OK, {"ok": True})
                if server_ref:
                    threading.Thread(target=server_ref[0].shutdown, daemon=True).start()
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown endpoint"})

    return SetupWebHandler


def run_web_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    csrf_token = secrets.token_urlsafe(24)
    server_ref: list[ThreadingHTTPServer] = []
    handler = make_handler(csrf_token, server_ref, bound_host=host)

    try:
        httpd = ThreadingHTTPServer((host, port), handler)
    except OSError as exc:
        print(setup.red(f"ERROR: Could not bind to {host}:{port} ({exc}). Try --port 8766."))
        return 1

    server_ref.append(httpd)
    actual_port = httpd.server_address[1]
    url = f"http://{host}:{actual_port}/"

    setup.banner("Smart Home Box — Web Setup Wizard")
    print(f"  Open in browser : {setup.green(url)}")
    if host in ("127.0.0.1", "localhost", "::1"):
        print(f"  Bound locally   : {host}:{actual_port} (private to this machine)")
    else:
        print(
            setup.yellow(
                f"  SECURITY WARNING: Bound to {host}:{actual_port} over unencrypted HTTP!\n"
                "                    Anyone on this network can view/submit secrets while running.\n"
                "                    Prefer an SSH tunnel instead: ssh -L 8765:127.0.0.1:8765 user@host"
            )
        )
    print("  Press Ctrl+C (or click 'Stop Setup Server' in the browser) when finished.\n")

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print(setup.yellow("\nWeb Setup Server stopped."))
    finally:
        httpd.server_close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Smart Home Box — OS-agnostic local Web Setup Wizard."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1 — local only).")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765).")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the web browser.")
    args = parser.parse_args()
    return run_web_server(host=args.host, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    sys.exit(main())
