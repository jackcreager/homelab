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

APP_RAM_MB = {
    "vaultwarden": 30,
    "mealie": 120,
    "audiobookshelf": 80,
    "jellyseerr": 120,
    "paperless": 400,
    "zigbee": 90,
    "scrypted": 150,
    "immich": 1700,
    "frigate": 900,
}


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def build_state() -> dict:
    env = setup.parse_env_file(setup.ENV_EXAMPLE)
    env_only = setup.parse_env_file(setup.ENV_FILE)
    env.update(env_only)
    ha_mode = env_only.get("HA_NETWORK_MODE") or setup.default_ha_network_mode()

    detected_ip = setup.detect_lan_ip()
    detected_cidr = setup.derive_lan_cidr(detected_ip) if detected_ip else None
    detected_tz = setup.detect_timezone()
    compose_cmd = setup.detect_compose_cmd()
    daemon_ok, daemon_msg = setup.check_docker_daemon()
    port53_warn = setup.check_port_53_linux()

    enabled_profiles = setup.parse_profiles(env.get("COMPOSE_PROFILES", ""))
    ts_ip, ts_login_url = setup.get_tailscale_status() if daemon_ok else ("", "")
    rd_key = setup.read_rustdesk_pubkey(wait_seconds=1)
    fb_pw = setup.get_filebrowser_initial_password() if daemon_ok else ""

    optional_catalog = []
    for app in setup.OPTIONAL_APPS:
        optional_catalog.append(
            {
                "profile": app["profile"],
                "name": app["name"],
                "desc": app["desc"],
                "ram": app["ram"],
                "ram_mb": APP_RAM_MB.get(app["profile"], 100),
                "enabled": app["profile"] in enabled_profiles,
                "subdomain": app["proxy"][0],
                "direct_tpl": app["direct_url"],
                "url": app.get("url", ""),
            }
        )

    return {
        "system": {
            "os": platform.system(),
            "arch": platform.machine(),
            "python": platform.python_version(),
            "stack_dir": str(setup.STACK_DIR),
            "env_exists": setup.ENV_FILE.is_file(),
            "compose_cmd": " ".join(compose_cmd) if compose_cmd else "",
            "daemon_ok": daemon_ok,
            "daemon_msg": daemon_msg,
            "port53_warn": port53_warn,
            "detected_ip": detected_ip or "",
            "detected_cidr": detected_cidr or "",
            "detected_tz": detected_tz,
        },
        "env": {
            "TZ": env.get("TZ") or detected_tz,
            "HOST_IP": env.get("HOST_IP") or detected_ip or "127.0.0.1",
            "LOCAL_DOMAIN": env.get("LOCAL_DOMAIN") or "home.lan",
            "HA_NETWORK_MODE": ha_mode,
            "HA_HOST_NETWORK": ha_mode.lower() == "host",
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
            "COMPOSE_PROFILES": ",".join(enabled_profiles),
            "IMMICH_UPLOAD_PATH": env.get("IMMICH_UPLOAD_PATH") or "./data/immich/library",
            "VAULTWARDEN_SIGNUPS": env.get("VAULTWARDEN_SIGNUPS") or "true",
            "DIUN_SCHEDULE": env.get("DIUN_SCHEDULE") or "0 8 * * *",
        },
        "optional_apps": optional_catalog,
        "live": {
            "tailscale_ip": ts_ip,
            "tailscale_login_url": ts_login_url,
            "rustdesk_pubkey": rd_key,
            "filebrowser_pw": fb_pw,
        },
    }


def _clean(payload: dict, key: str, default: str = "") -> str:
    return setup.sanitize_env_value(str(payload.get(key, default)))


def validate_and_save_payload(payload: dict) -> tuple[bool, list[str], dict[str, str], list[str]]:
    errors: list[str] = []

    tz = _clean(payload, "TZ") or "America/Chicago"
    host_ip = _clean(payload, "HOST_IP") or "127.0.0.1"
    local_domain = _clean(payload, "LOCAL_DOMAIN") or "home.lan"
    media_path = _clean(payload, "MEDIA_PATH") or "./media"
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
    ha_net_env = setup.resolve_ha_network_env("host" if ha_host_network else "bridge")

    raw_profiles = payload.get("PROFILES", [])
    if isinstance(raw_profiles, str):
        profiles = setup.parse_profiles(raw_profiles)
    elif isinstance(raw_profiles, list):
        profiles = setup.parse_profiles(",".join(str(x) for x in raw_profiles))
    else:
        profiles = []

    ip_err = setup.validate_ipv4(host_ip)
    if ip_err:
        errors.append(f"Host IP: {ip_err}")

    dom_err = setup.validate_domain(local_domain)
    if dom_err:
        errors.append(f"Local Domain: {dom_err}")

    routes_err = setup.validate_routes(ts_routes)
    if routes_err:
        errors.append(f"Tailscale Routes: {routes_err}")

    if not pihole_pw:
        errors.append("Pi-hole Password cannot be empty.")
    if not npm_pw:
        errors.append("Nginx Proxy Manager Password cannot be empty.")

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
            **ha_net_env,
            "MEDIA_PATH": media_path,
            "PIHOLE_PASSWORD": pihole_pw,
            "PIHOLE_UPSTREAM_DNS": pihole_upstreams,
            "PIHOLE_DNSSEC": pihole_dnssec,
            "NPM_EMAIL": npm_email,
            "NPM_PASSWORD": npm_pw,
            "TS_HOSTNAME": ts_hostname,
            "TS_AUTHKEY": ts_authkey,
            "TS_ROUTES": ts_routes,
            "TS_EXTRA_ARGS": " ".join(extra_tokens),
            "RUSTDESK_RELAY_HOST": rd_relay,
            "COMPOSE_PROFILES": ",".join(profiles),
        }
    )

    if payload.get("IMMICH_UPLOAD_PATH"):
        values["IMMICH_UPLOAD_PATH"] = str(payload["IMMICH_UPLOAD_PATH"]).strip()
    if "VAULTWARDEN_SIGNUPS" in payload:
        values["VAULTWARDEN_SIGNUPS"] = (
            "true" if str(payload["VAULTWARDEN_SIGNUPS"]).lower() in ("true", "1", "yes") else "false"
        )
    if payload.get("DIUN_SCHEDULE"):
        values["DIUN_SCHEDULE"] = str(payload["DIUN_SCHEDULE"]).strip()

    notes = setup.ensure_optional_secrets(values, profiles)

    if create_media:
        media_dir = Path(media_path)
        if not media_dir.is_absolute():
            media_dir = setup.STACK_DIR / media_dir
        if not media_dir.exists():
            media_dir.mkdir(parents=True, exist_ok=True)
            notes.append(f"Created media directory: {media_dir}")

    setup.write_env_file(setup.ENV_FILE, values)
    notes.append(f"Saved configuration to {setup.ENV_FILE.name}")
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
        <button class="btn sm" id="backupBtn" type="button">Create Backup</button>
        <button class="btn sm danger" id="shutdownBtn" type="button">Stop Setup Server</button>
      </div>
    </div>
  </header>

  <main class="container">
    <div id="alertBox" class="alert-box" role="alert"></div>

    <!-- System Preflight -->
    <div class="preflight" id="preflightGrid"></div>

    <!-- Section 1: Core Network & Paths -->
    <section class="card">
      <div class="card-head">
        <h2>1. Core Network, Timezone &amp; Media</h2>
        <span>Auto-detected defaults from this machine</span>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="f_TZ">Timezone (IANA)</label>
          <input id="f_TZ" type="text" placeholder="America/Chicago" />
          <small>Used by all containers for logs, schedules, and Home Assistant.</small>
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
        <div class="field">
          <label for="f_LOCAL_DOMAIN">Local Domain Suffix (LOCAL_DOMAIN)</label>
          <input id="f_LOCAL_DOMAIN" type="text" placeholder="home.lan" />
          <small>Creates <code>home.&lt;domain&gt;</code>, <code>ha.&lt;domain&gt;</code>, <code>pdf.&lt;domain&gt;</code>, etc.</small>
        </div>
        <div class="field">
          <label for="f_MEDIA_PATH">Jellyfin &amp; FileBrowser Media Path (MEDIA_PATH)</label>
          <input id="f_MEDIA_PATH" type="text" placeholder="./media" />
          <label class="check-row"><input id="f_CREATE_MEDIA_DIR" type="checkbox" checked /> Create folder automatically if missing</label>
        </div>
        <div class="field" style="grid-column: 1 / -1;">
          <label>Home Assistant LAN Device Discovery</label>
          <label class="check-row">
            <input id="f_HA_HOST_NETWORK" type="checkbox" />
            <span>Enable <code>network_mode: host</code> via <code>docker-compose.ha-host.yml</code> (auto-wires Nginx Proxy Manager via <code>host.docker.internal:8123</code>)</span>
          </label>
          <small id="haNetHint">Lets Home Assistant auto-discover LAN smart devices (mDNS, SSDP/UPnP, Matter, HomeKit, Sonos, Cast, Shelly, Hue, ESPHome). Recommended ON for Linux; keep OFF on macOS/Windows Docker Desktop.</small>
        </div>
      </div>
    </section>

    <!-- Section 2: Credentials & DNS -->
    <section class="card">
      <div class="card-head">
        <h2>2. Pi-hole DNS &amp; Nginx Proxy Manager Credentials</h2>
        <span>NPM default login rotates automatically on first boot</span>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="f_PIHOLE_PASSWORD">Pi-hole Admin Password</label>
          <div class="input-row">
            <input id="f_PIHOLE_PASSWORD" type="password" />
            <button class="btn sm toggle-pw" data-target="f_PIHOLE_PASSWORD" type="button">Show</button>
            <button class="btn sm gen-pw" data-target="f_PIHOLE_PASSWORD" type="button">Gen</button>
          </div>
          <small>Used for Pi-hole (:8053/admin) and the live Homepage widget.</small>
        </div>
        <div class="field">
          <label for="f_PIHOLE_UPSTREAM_DNS">Pi-hole Upstream DNS</label>
          <input id="f_PIHOLE_UPSTREAM_DNS" type="text" placeholder="1.1.1.1;9.9.9.9" />
          <label class="check-row"><input id="f_PIHOLE_DNSSEC" type="checkbox" checked /> Enable DNSSEC validation</label>
        </div>
        <div class="field">
          <label for="f_NPM_EMAIL">Nginx Proxy Manager Admin Email</label>
          <input id="f_NPM_EMAIL" type="email" placeholder="you@example.com" />
          <small>Choose your real email &mdash; auto-rotated from <code>admin@example.com</code> on first boot.</small>
        </div>
        <div class="field">
          <label for="f_NPM_PASSWORD">Nginx Proxy Manager Admin Password</label>
          <div class="input-row">
            <input id="f_NPM_PASSWORD" type="password" />
            <button class="btn sm toggle-pw" data-target="f_NPM_PASSWORD" type="button">Show</button>
            <button class="btn sm gen-pw" data-target="f_NPM_PASSWORD" type="button">Gen</button>
          </div>
          <small>Auto-rotated from <code>changeme</code> on first boot &amp; synced to Homepage widget.</small>
        </div>
      </div>
    </section>

    <!-- Section 3: Tailscale & RustDesk -->
    <section class="card">
      <div class="card-head">
        <h2>3. Tailscale VPN &amp; Private RustDesk Server</h2>
        <span>Zero router port forwarding &bull; Encrypted-only (-k _)</span>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="f_TS_HOSTNAME">Tailscale Device Name (TS_HOSTNAME)</label>
          <input id="f_TS_HOSTNAME" type="text" placeholder="smart-home-box" />
          <small>Name shown in your Tailscale Admin Console.</small>
        </div>
        <div class="field">
          <label for="f_TS_AUTHKEY">Tailscale Reusable Auth Key (Optional)</label>
          <div class="input-row">
            <input id="f_TS_AUTHKEY" type="password" placeholder="tskey-auth-... (or leave blank)" />
            <button class="btn sm toggle-pw" data-target="f_TS_AUTHKEY" type="button">Show</button>
          </div>
          <small>Create at <a href="https://login.tailscale.com/admin/settings/keys" target="_blank" rel="noopener">Tailscale Admin &rarr; Keys</a>, or leave blank for browser login.</small>
        </div>
        <div class="field">
          <label for="f_TS_ROUTES">Advertised Subnet Routes (TS_ROUTES)</label>
          <div class="input-row">
            <input id="f_TS_ROUTES" type="text" placeholder="172.30.0.0/24,192.168.1.0/24" />
            <button class="btn sm" id="autoRoutesBtn" type="button">Auto-Fill</button>
          </div>
          <small>Include <code>172.30.0.0/24</code> + your home LAN CIDR, then approve in Tailscale Admin.</small>
        </div>
        <div class="field">
          <label for="f_RUSTDESK_RELAY_HOST">RustDesk Relay Host (Optional)</label>
          <input id="f_RUSTDESK_RELAY_HOST" type="text" placeholder="Leave blank to use HOST_IP" />
          <label class="check-row"><input id="f_TS_EXIT_NODE" type="checkbox" /> Advertise Tailscale Exit Node (<code>--advertise-exit-node</code>)</label>
        </div>
      </div>
    </section>

    <!-- Section 4: Optional Add-On Apps -->
    <section class="card">
      <div class="card-head">
        <h2>4. Optional Add-On Apps (Auto-Start Profiles)</h2>
        <div>
          <button class="btn sm" id="selectNoneBtn" type="button">Core Only (None)</button>
          <button class="btn sm" id="selectLightBtn" type="button">Enable Lightweight Picks</button>
        </div>
      </div>
      <div class="ram-bar-wrap">
        <div>
          <strong>Estimated Idle RAM (8 GB NUC Guide):</strong>
          <span id="ramText">~2.1 GB / 8.0 GB</span>
        </div>
        <div class="ram-meter"><div class="ram-fill" id="ramFill" style="width:26%;"></div></div>
      </div>
      <div class="opt-grid" id="optGrid"></div>
    </section>

    <!-- Live Status & Connection Details -->
    <section class="card" id="liveSection">
      <div class="card-head">
        <h2>Live Stack Status &amp; Connection Details</h2>
        <button class="btn sm" id="refreshBtn" type="button">Refresh Live Status</button>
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

  <script>
    const CSRF_TOKEN = "__CSRF_TOKEN__";
    let STATE = null;
    const selectedProfiles = new Set();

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
      ["saveOnlyBtn", "connectOnlyBtn", "launchBtn", "backupBtn", "refreshBtn"].forEach((id) => {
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
      let totalMb = 2100; // Core 17 containers idle estimate
      if (STATE) {
        STATE.optional_apps.forEach((app) => {
          if (selectedProfiles.has(app.profile)) totalMb += app.ram_mb;
        });
      }
      const gb = (totalMb / 1024).toFixed(1);
      const pct = Math.min(100, Math.round((totalMb / 8192) * 100));
      const fill = document.getElementById("ramFill");
      fill.style.width = pct + "%";
      fill.style.background = totalMb > 5600 ? "var(--rose)" : totalMb > 4000 ? "var(--amber)" : "var(--green)";
      const note = totalMb > 5600 ? " (consider 16 GB RAM)" : totalMb > 4000 ? " (moderate on 8 GB)" : " (comfortable on 8 GB NUC)";
      document.getElementById("ramText").textContent = `~${gb} GB / 8.0 GB${note}`;
    }

    function renderOptionalApps() {
      const grid = document.getElementById("optGrid");
      grid.innerHTML = "";
      STATE.optional_apps.forEach((app) => {
        const isOn = selectedProfiles.has(app.profile);
        const card = document.createElement("div");
        card.className = "opt-card" + (isOn ? " on" : "");
        card.innerHTML = `
          <div class="opt-top">
            <span class="opt-name">${app.name}</span>
            <span class="opt-pill">${isOn ? "Auto-Start ON" : "OFF (0 MB)"}</span>
          </div>
          <div class="opt-desc">${app.desc}</div>
          <div class="ram-tag ${app.ram === "heavy" ? "heavy" : ""}">Profile: <code>${app.profile}</code> &bull; Proxy: <code>${app.subdomain}.${document.getElementById("f_LOCAL_DOMAIN").value || "home.lan"}</code>${app.url ? ` &bull; <a href="${app.url}" target="_blank" rel="noopener" onclick="event.stopPropagation()" style="color:var(--accent);text-decoration:none;font-weight:600;">About ${app.name} &#8599;</a>` : ""}</div>
        `;
        card.addEventListener("click", () => {
          if (selectedProfiles.has(app.profile)) selectedProfiles.delete(app.profile);
          else selectedProfiles.add(app.profile);
          renderOptionalApps();
          updateRamMeter();
        });
        grid.appendChild(card);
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
      if (s.port53_warn) {
        showAlert("error", "<strong>Linux Port 53 Notice:</strong> <code>systemd-resolved</code> appears to be listening on port 53. If Pi-hole fails to start, disable <code>DNSStubListener=no</code> in <code>/etc/systemd/resolved.conf</code>.");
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
        HA_HOST_NETWORK: document.getElementById("f_HA_HOST_NETWORK").checked,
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
        PROFILES: Array.from(selectedProfiles),
      };
    }

    function hydrateForm(state) {
      STATE = state;
      const e = state.env;
      ["TZ","HOST_IP","LOCAL_DOMAIN","MEDIA_PATH","PIHOLE_PASSWORD","PIHOLE_UPSTREAM_DNS","NPM_EMAIL","NPM_PASSWORD","TS_HOSTNAME","TS_AUTHKEY","TS_ROUTES","RUSTDESK_RELAY_HOST"].forEach((k) => {
        const el = document.getElementById("f_" + k);
        if (el) el.value = e[k] || "";
      });
      document.getElementById("f_PIHOLE_DNSSEC").checked = String(e.PIHOLE_DNSSEC).toLowerCase() !== "false";
      document.getElementById("f_TS_EXIT_NODE").checked = !!e.TS_EXIT_NODE;
      document.getElementById("f_HA_HOST_NETWORK").checked = !!e.HA_HOST_NETWORK;

      selectedProfiles.clear();
      state.optional_apps.forEach((a) => { if (a.enabled) selectedProfiles.add(a.profile); });

      renderPreflight();
      renderOptionalApps();
      updateRamMeter();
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

    document.getElementById("selectNoneBtn").addEventListener("click", () => {
      selectedProfiles.clear();
      renderOptionalApps();
      updateRamMeter();
    });
    document.getElementById("selectLightBtn").addEventListener("click", () => {
      selectedProfiles.clear();
      ["vaultwarden", "mealie", "audiobookshelf", "jellyseerr"].forEach((p) => selectedProfiles.add(p));
      renderOptionalApps();
      updateRamMeter();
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

                buf = io.StringIO()
                dozzle_notes = setup.ensure_dozzle_auth(values)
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

                enabled = setup.parse_profiles(values.get("COMPOSE_PROFILES", ""))
                with contextlib.redirect_stdout(buf):
                    npm_ok = setup.wire_nginx_proxy_manager(
                        npm_url=os.environ.get("NPM_URL", "http://127.0.0.1:81"),
                        email=values["NPM_EMAIL"],
                        password=values["NPM_PASSWORD"],
                        domain=values["LOCAL_DOMAIN"],
                        enabled_profiles=enabled,
                        ha_upstream_host=values.get("HA_UPSTREAM_HOST", "homeassistant"),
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
                    )
                self._send_json(HTTPStatus.OK, {"ok": ok, "log": strip_ansi(buf.getvalue())})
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
