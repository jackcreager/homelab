<div align="center">

# Homelab — Smart Home Box

**A pre-wired, self-hosted Docker Compose stack for turning any mini-PC, Intel NUC, or desktop into a 24/7 smart home, media, networking, and remote-access server.**

[![Docker Compose](https://img.shields.io/badge/Docker%20Compose-v2-2496ED?logo=docker&logoColor=white)](./docker-compose.yml)
[![Python 3](https://img.shields.io/badge/Setup%20Wizard-Python%203%20(Zero%20Deps)-3776AB?logo=python&logoColor=white)](./setup.py)
[![Platforms](https://img.shields.io/badge/Platforms-Linux%20%7C%20macOS%20%7C%20Windows-informational)](#prerequisites)
[![Containers](https://img.shields.io/badge/Stack-18%20Core%20%2B%209%20Add--Ons-2ea44f)](#whats-included)

[Features](#highlights) · [Architecture](#architecture) · [What's Included](#whats-included) · [Quick Start](#quick-start) · [HA LAN Discovery](#home-assistant-lan-device-discovery) · [Remote Access](#remote-access) · [Post-Install](#first-time-app-setup)

</div>

---

Every service, config file, reverse-proxy rule, local DNS record (`*.home.lan`), dashboard widget, VPN subnet router, private RustDesk server, and persistent data directory lives inside a single portable folder.

> [!TIP]
> **Built-in Offline Guides:**
> - **Household User Guide:** Open [`user-guide.html`](./user-guide.html) (or `http://<HOST_IP>:8123/local/user-guide.html`) for a plain-English **Everyday Guide**, printable cheat sheet, and source-app directory.
> - **Technical & Security Reference:** Open [`technical-guide.html`](./technical-guide.html) (or `http://<HOST_IP>:8123/local/technical-guide.html`) for the full engineering deep-dive covering architecture decisions, port & bind matrix, directory permissions, Docker socket boundaries, and exact per-app specs.

---

## Highlights

- **Guided Browser & Terminal Setup** — Zero-dependency Python 3 wizard (`setup.py --web` or `setup.py`) auto-detects your timezone, LAN IP, and subnet, estimates RAM usage as you toggle add-ons, generates `.env`, starts containers, rotates Nginx Proxy Manager's default credentials, and auto-registers all WebSocket reverse-proxy hosts.
- **1-Command Fresh Linux Bootstrap** — [`bootstrap.sh`](./bootstrap.sh) turns a fresh Ubuntu/Debian mini-PC into a running homelab over SSH: installs Docker Engine + Compose v2, frees Port 53 from `systemd-resolved`, enables IP forwarding for Tailscale, clones the repo, and launches the Web Setup Wizard.
- **Pre-Wired Networking & Local DNS** — Pinned Docker bridge network (`smarthome`, `172.30.0.0/24`) with static IPs for core infrastructure, Pi-hole v6 local DNS + DNSSEC for all 22 `*.home.lan` hostnames, automatic Linux **host networking** (`docker-compose.ha-host.yml`) for Home Assistant LAN IoT discovery, and pre-configured `trusted_proxies` so `ha.home.lan` works with zero `400 Bad Request` errors.
- **Zero Port Forwarding Remote Access** — Tailscale kernel-mode subnet router (plus optional exit node) and a private encrypted RustDesk ID/relay server (`-k _`) give you full LAN, `*.home.lan`, Pi-hole, and remote desktop access from anywhere without opening router ports.
- **Defense-in-Depth Container Hardening** — Read-only `docker-socket-proxy` (`POST=0`, `EXEC=0`) replaces raw `docker.sock` mounts on monitoring/dashboard containers, `security_opt: no-new-privileges:true` across app containers, fail-closed bcrypt login for Dozzle, loopback-restricted internal APIs (Mosquitto `:1883`, Frigate `:5000`), and `chmod 600` on `.env` and backups.
- **Modular 8 GB RAM Friendly Design** — 18 lightweight core containers idle around **~1.8–2.5 GB RAM**, hardened with log rotation (`10 MB × 3`), healthchecks, Stirling-PDF memory limits, and 14-day Home Assistant recorder retention. Enable any of the **9 optional add-on stacks** on demand with `python3 setup.py --apps` (**0 MB RAM** while disabled).
- **Live Dashboard Out of the Box** — Homepage auto-discovers active core and optional apps via Docker labels with live CPU/RAM/status badges and pre-wired Pi-hole v6 + Nginx Proxy Manager widgets.

---

## Architecture

```mermaid
flowchart LR
    Client["LAN / Tailscale Clients"] -->|"DNS :53"| Pihole["Pi-hole v6 · 172.30.0.53 (*.home.lan)"]
    Client -->|"HTTP/HTTPS :80/:443"| NPM["Nginx Proxy Manager · 172.30.0.100"]
    Client -->|"WireGuard VPN"| TS["Tailscale Subnet Router · 172.30.0.250"]
    Client -->|"Encrypted RDP (-k _)"| RD["RustDesk hbbs/hbbr · 172.30.0.120–121"]

    TS -.->|"Routes 172.30.0.0/24 + LAN"| NPM
    TS -.->|"Split DNS"| Pihole

    subgraph Net["Docker Network: smarthome (172.30.0.0/24)"]
        NPM --> Home["Homepage Dashboard"]
        NPM --> Media["Jellyfin + Rebel IPTV"]
        NPM --> Tools["FileBrowser + Stirling-PDF"]
        NPM --> Ops["Portainer · Uptime Kuma · Beszel · Dozzle · Diun"]
        NPM -.-> Optional["Optional Profiles (Immich, Vaultwarden, Frigate, ...)"]
    end

    NPM -->|"host.docker.internal:8123 (Linux host mode)"| HA["Home Assistant (Host Network on Linux · Full LAN mDNS/SSDP/Matter)"]
```

---

## What's Included

### Core Stack (18 Containers — Enabled by Default)

| Category | Service | Direct URL / Ports | Local Domain (`*.home.lan`) | Role |
| :--- | :--- | :--- | :--- | :--- |
| **Security** | [Docker Socket Proxy](https://github.com/Tecnativa/docker-socket-proxy) | `127.0.0.1:2375` *(loopback-only)* | — | Read-only Docker API broker (`POST=0`, `EXEC=0`) for monitoring apps |
| **Dashboard** | [Homepage](https://gethomepage.dev) | `http://<HOST_IP>:3000` | `http://home.home.lan` | Unified dashboard with live widgets & Docker auto-discovery |
| **Smart Home** | [Home Assistant](https://www.home-assistant.io) | `http://<HOST_IP>:8123` | `http://ha.home.lan` | Smart home automation hub (pre-trusted for NPM & Tailscale) |
| **Media** | [Jellyfin](https://jellyfin.org) | `http://<HOST_IP>:8096` | `http://jellyfin.home.lan` | Self-hosted media server with optional Intel QuickSync |
| **Media** | [Rebel IPTV](https://rebeliptv.com) | `http://<HOST_IP>:8080` | `http://iptv.home.lan` | Live TV tuner / EPG bridge for Jellyfin |
| **Tools & Files** | [FileBrowser](https://filebrowser.org) | `http://<HOST_IP>:8085` | `http://files.home.lan` | Web file manager for media and shared folders |
| **Tools & Files** | [Stirling-PDF](https://www.stirlingpdf.com) | `http://<HOST_IP>:8086` | `http://pdf.home.lan` | Local PDF Swiss Army knife (merge, split, OCR, convert) |
| **Networking** | [Pi-hole v6](https://pi-hole.net) | `http://<HOST_IP>:8053/admin` (`53`) | `http://pihole.home.lan/admin` | Network-wide ad blocker & `*.home.lan` local DNS (`172.30.0.53`) |
| **Networking** | [Nginx Proxy Manager](https://nginxproxymanager.com) | `http://<HOST_IP>:81` (`80`/`443`) | `http://proxy.home.lan` | Reverse proxy with WebSockets & SSL (`172.30.0.100`) |
| **Remote Access** | [Tailscale](https://tailscale.com) | Tailscale Admin Console | — | Mesh VPN subnet router & optional exit node (`172.30.0.250`) |
| **Remote Access** | [RustDesk (`hbbs` + `hbbr`)](https://rustdesk.com) | TCP `21115–21117`, UDP `21116` | `rustdesk.home.lan` | Private key-enforced remote desktop server (`172.30.0.120–121`) |
| **Infrastructure** | [Portainer CE](https://www.portainer.io) | `https://<HOST_IP>:9443` | `http://portainer.home.lan` | Docker container management UI |
| **Infrastructure** | [Uptime Kuma v2](https://uptime.kuma.pet) | `http://<HOST_IP>:3001` | `http://uptime.home.lan` | Service uptime monitoring & status pages |
| **Infrastructure** | [Beszel Hub + Agent](https://beszel.dev) | `http://<HOST_IP>:8090` | `http://metrics.home.lan` | Lightweight host & container resource metrics |
| **Infrastructure** | [Dozzle](https://dozzle.dev) | `http://<HOST_IP>:8888` *(auth-gated)* | `http://logs.home.lan` | Real-time Docker log viewer (bcrypt login auto-provisioned by `setup.py`) |
| **Infrastructure** | [Diun](https://crazymax.dev/diun/) | Background (`0 8 * * *`) | — | Daily Docker image update notifications (Discord / ntfy) |

### Optional Add-On Profiles (Off by Default — 0 MB RAM Until Enabled)

All 9 add-on stacks are pre-wired in [`docker-compose.yml`](./docker-compose.yml) via Docker Compose `profiles:` (`COMPOSE_PROFILES` in `.env`). Toggle any of them anytime via **`python3 setup.py --apps`** or the Web Setup Wizard.

| Profile | Application | Direct URL / Ports | Local Domain | Approx. RAM |
| :--- | :--- | :--- | :--- | :--- |
| `vaultwarden` | [**Vaultwarden**](https://github.com/dani-garcia/vaultwarden) *(Bitwarden-compatible passwords)* | `http://<HOST_IP>:8222` *(HTTPS required for login)* | `http://vault.home.lan` | ~30 MB |
| `audiobookshelf` | [**Audiobookshelf**](https://www.audiobookshelf.org) *(Audiobooks & podcasts)* | `http://<HOST_IP>:13378` | `http://books.home.lan` | ~80 MB |
| `zigbee` | [**Mosquitto**](https://mosquitto.org) + [**Zigbee2MQTT**](https://www.zigbee2mqtt.io) *(Zigbee smart devices)* | `http://<HOST_IP>:8081` (`127.0.0.1:1883` MQTT) | `http://zigbee.home.lan` | ~90 MB |
| `mealie` | [**Mealie**](https://mealie.io) *(Self-hosted recipe manager)* | `http://<HOST_IP>:9925` | `http://recipes.home.lan` | ~120 MB |
| `jellyseerr` | [**Jellyseerr**](https://github.com/fallenbagel/jellyseerr) *(Family media request portal)* | `http://<HOST_IP>:5055` | `http://requests.home.lan` | ~120 MB |
| `scrypted` | [**Scrypted**](https://www.scrypted.app) *(HomeKit Secure Video / cameras)* | `https://<HOST_IP>:10443` (`11080` HTTP) | `http://scrypted.home.lan` | ~150 MB |
| `paperless` | [**Paperless-ngx**](https://docs.paperless-ngx.com) *(OCR document archive)* | `http://<HOST_IP>:8010` | `http://docs.home.lan` | ~400 MB |
| `frigate` | [**Frigate NVR**](https://frigate.video) *(Local AI camera NVR + Mosquitto)* | `https://<HOST_IP>:8971` (`127.0.0.1:5000`, `8554`, `8555`) | `http://cameras.home.lan` | ~0.5–1.5 GB |
| `immich` | [**Immich**](https://immich.app) *(Self-hosted Google Photos, 4 containers)* | `http://<HOST_IP>:2283` | `http://photos.home.lan` | ~1.5–2 GB |

---

## Prerequisites

| Requirement | Minimum (Core Stack) | Recommended (Core + Heavy Add-Ons) |
| :--- | :--- | :--- |
| **OS** | Ubuntu / Debian Linux, macOS, or Windows | Ubuntu Server / Debian on a dedicated mini-PC or Intel NUC |
| **RAM** | 4–8 GB *(core stack idles at ~1.8–2.5 GB)* | 16 GB+ *(if running Immich, Frigate, and Paperless together)* |
| **Storage** | 32 GB SSD + media storage | 256 GB+ NVMe SSD + external/NAS media drive |
| **Software** | Docker Engine / Desktop with Compose v2 + Python 3 | *(Installed automatically on Ubuntu/Debian by `bootstrap.sh`)* |

---

## Quick Start

### Option 1: Fresh Ubuntu / Debian Mini-PC or Intel NUC (Recommended)

Start from a brand-new Linux install with no Docker or Git required:

1. **SSH into your mini-PC with an encrypted local tunnel for the setup UI:**
   ```bash
   ssh -L 8765:127.0.0.1:8765 user@<NUC-IP>
   ```
2. **Run the one-command bootstrap:**
   ```bash
   curl -fsSL https://raw.githubusercontent.com/jackcreager/homelab/main/bootstrap.sh | bash -s -- --web
   ```
   > [!NOTE]
   > Prefer inspecting before executing? Download [`bootstrap.sh`](./bootstrap.sh) first, review it, and run `bash bootstrap.sh --web`. For pure terminal setup over SSH without port forwarding, omit `--web` and run `cd ~/homelab && python3 setup.py`.
3. **Open [`http://127.0.0.1:8765`](http://127.0.0.1:8765) on your laptop** — review auto-detected settings, set passwords, toggle optional apps, and click **Save, Launch & Auto-Wire**.

### Option 2: Existing Docker Host (macOS, Linux, or Windows)

```bash
git clone https://github.com/jackcreager/homelab.git
cd homelab
```

Launch either the **Browser Setup Wizard** (opens `http://127.0.0.1:8765`) or the **Terminal Wizard** (Python 3 standard library only — no `pip install`):

```bash
# Browser Web UI (recommended)
python3 setup.py --web      # Windows: python setup.py --web

# Terminal UI
python3 setup.py            # Windows: python setup.py
```

Once complete, open your dashboard at **`http://<HOST_IP>:3000`** (or `http://home.home.lan` once Pi-hole DNS is active).

<details>
<summary><strong>Option 3: Manual Setup (<code>.env</code> + Helper Scripts)</strong></summary>

1. Copy [`.env.example`](./.env.example) to `.env` and edit at minimum:
   - `TZ` — your IANA timezone (e.g., `America/Chicago`)
   - `HOST_IP` — your box's static LAN IP (e.g., `192.168.1.50`) or `127.0.0.1` for local testing
   - `PIHOLE_PASSWORD`, `NPM_EMAIL`, `NPM_PASSWORD` — strong custom credentials
   - `MEDIA_PATH` — path to your Movies/TV directory
   - `TS_AUTHKEY` & `TS_ROUTES` — optional Tailscale reusable key and LAN CIDR (e.g., `172.30.0.0/24,192.168.1.0/24`)
2. Start the stack and auto-wire proxy hosts:
   - **macOS / Linux:** `./start.sh`
   - **Windows (PowerShell):** `.\start.ps1`

</details>

### Management CLI Reference

| Command | Description |
| :--- | :--- |
| `python3 setup.py --web` | Launch the local browser setup wizard (`--host`, `--port`, `--no-browser`) |
| `python3 setup.py --apps` | Interactively enable/disable optional add-on profiles and apply immediately |
| `python3 setup.py --configure-only` | Configure `.env` and add-on profiles without starting containers |
| `python3 setup.py --connect-only` | Rotate default NPM login if needed, re-wire proxy hosts, and print live Tailscale/RustDesk/FileBrowser info |
| `python3 setup.py --backup` | Create a timestamped `.tar.gz` snapshot of `.env`, `docker-compose.yml`, and `./data/` (excluding Jellyfin cache) in `./backups/` |

---

## Home Assistant LAN Device Discovery

A common pitfall with running Home Assistant in Docker is **isolated bridge networking**: Docker's NAT bridge blocks Layer-2 broadcast and multicast traffic (**mDNS / Zeroconf**, **SSDP / UPnP**, **Matter / Thread**, **HomeKit**, **Sonos**, **Google Cast**, **Philips Hue**, **Shelly**, **ESPHome**, **WLED**), leaving Home Assistant unable to see devices on your home LAN.

This stack handles it automatically without breaking reverse-proxy routing or causing `git pull` conflicts:

- **Linux (Ubuntu / Debian mini-PC or NUC — Automatic):** `setup.py` and `setup_web.py` default **Home Assistant Host Networking** to **ON**, writing `COMPOSE_FILE=docker-compose.yml:docker-compose.ha-host.yml` into `.env`. Home Assistant attaches directly to your host NIC (`network_mode: host`) so LAN auto-discovery works out of the box, while Nginx Proxy Manager, Homepage, and Uptime Kuma reach it seamlessly via `host.docker.internal:8123` (`extra_hosts: host-gateway`) and pinned `trusted_proxies` (`172.30.0.100`, `172.17.0.1`) in [`data/homeassistant/configuration.yaml`](./data/homeassistant/configuration.yaml).
- **Connecting Companion Apps in Host Mode:** Because Home Assistant runs on the host network while add-ons stay on the `smarthome` bridge, point Home Assistant integrations at `127.0.0.1:<PORT>` (e.g., Mosquitto MQTT at `127.0.0.1:1883`, Frigate at `127.0.0.1:5000`, Jellyfin at `127.0.0.1:8096`).
- **Linux Firewall (`ufw`) Note:** If you enable `ufw` on Ubuntu, allow the Docker bridge to reach Home Assistant on port `8123` so `ha.home.lan` continues proxying cleanly:
  ```bash
  sudo ufw allow in from 172.30.0.0/24 to any port 8123 proto tcp
  ```
- **macOS & Windows (Docker Desktop):** Docker Desktop runs containers inside a virtualized Linux VM behind NAT, so `network_mode: host` does not expose your Mac/PC's physical LAN interface for multicast discovery. The setup wizard automatically keeps `bridge` mode on macOS/Windows (you can still add LAN devices manually by IP while testing, then deploy on Linux for full auto-discovery).

---

## Remote Access

### Tailscale Subnet Router & Pi-hole Split DNS

1. **Approve Subnet Routes:** In [Tailscale Admin → Machines](https://login.tailscale.com/admin/machines), click `...` on `smart-home-box` → **Edit route settings**, and approve:
   - `172.30.0.0/24` *(Docker `smarthome` network)*
   - Your home LAN subnet (e.g., `192.168.1.0/24`) if configured in `TS_ROUTES`
   - **Use as exit node** *(only if you added `--advertise-exit-node` to `TS_EXTRA_ARGS`)*
2. **Enable `*.home.lan` & Ad-Blocking Remotely:** In [Tailscale Admin → DNS](https://login.tailscale.com/admin/dns), add a **Nameserver** pointing to your box's LAN `HOST_IP` (or `172.30.0.53`, which also works on Docker Desktop). Choose **Override local DNS** for ad-blocking everywhere, or restrict it to `home.lan` for Split DNS.

### Private Encrypted RustDesk Server

RustDesk runs with `-k _` (strict key-only encryption) and needs **zero public port forwarding** when used over LAN and Tailscale.

1. Retrieve your public key from the `setup.py` summary or via:
   ```bash
   cat ./data/rustdesk/id_ed25519.pub
   ```
2. On each RustDesk desktop/mobile client, open **Settings → Network → ID/Relay Server**:
   - **ID Server:** `<HOST_IP>`, `rustdesk.home.lan` *(with Pi-hole DNS)*, or `172.30.0.120` *(direct over Tailscale)*
   - **Relay Server:** leave blank *(auto-advertised by `hbbs`)*, or enter `172.30.0.121` when using direct Docker IPs
   - **Key:** paste the contents of `id_ed25519.pub`

---

## First-Time App Setup

A few services generate private credentials only after you create your personal admin account on first visit:

1. **Portainer (`https://<HOST_IP>:9443`)** — Create your admin user within 5 minutes of startup. If the security window times out before you visit, run `docker compose restart portainer`.
2. **FileBrowser (`http://<HOST_IP>:8085`)** — Log in as `admin` using the generated password printed by `setup.py` (or `docker logs filebrowser`), then change it under **Settings**.
3. **Beszel Agent (`http://<HOST_IP>:8090`)** — Create your account → **Add System** → set **Host / IP** to `/beszel_socket/beszel.sock` → paste the generated `KEY` and `TOKEN` into `BESZEL_KEY` / `BESZEL_TOKEN` in `.env` and run `docker compose up -d`.
4. **Rebel IPTV → Jellyfin Live TV (`http://<HOST_IP>:8096`)** — In Jellyfin **Dashboard → Live TV**:
   - **Tuner Devices** → `+` → **HDHomeRun** → `http://iptv:8080` *(or M3U Tuner → `http://iptv:8080/playlist`)*
   - **TV Guide Data Providers** → `+` → **XMLTV** → `http://iptv:8080/epg.xml`
   *(Append `?key=YOUR_KEY` if you enable Rebel IPTV security.)*
5. **Nginx Proxy Manager (`http://<HOST_IP>:81`)** — If you configured custom `NPM_EMAIL` / `NPM_PASSWORD` in `.env`, `setup.py` automatically rotates NPM's default `admin@example.com` / `changeme` credentials on first boot.
6. **Optional Homepage Widgets & Diun Notifications** — Add your API tokens (`PORTAINER_API_KEY`, `JELLYFIN_API_KEY`, `HA_LONG_LIVED_TOKEN`, `UPTIME_KUMA_SLUG`, `TS_API_KEY` / `TS_DEVICE_ID`, `BESZEL_EMAIL` / `BESZEL_PASSWORD`) or `DIUN_DISCORD_WEBHOOK` / `DIUN_NTFY_TOPIC` to `.env`, uncomment the matching labels in `docker-compose.yml`, and run `docker compose up -d`.

<details>
<summary><strong>Recommended Uptime Kuma Monitors (<code>http://&lt;HOST_IP&gt;:3001</code>)</strong></summary>

**HTTP(s) Monitors (internal Docker hostnames):**
- `http://homepage:3000`
- `http://host.docker.internal:8123` *(Linux host mode; use `http://homeassistant:8123` in bridge mode)*
- `http://jellyfin:8096/health`
- `http://iptv:8080`
- `http://filebrowser:80`
- `http://stirling-pdf:8080/api/v1/info/status`
- `http://beszel:8090`
- `http://dozzle:8080`
- `http://pihole:80/admin`
- `http://nginx-proxy-manager:81/api/`
- `http://portainer:9000/api/status`

**TCP Port Monitors:**
- `rustdesk-hbbs` on port `21116`
- `rustdesk-hbbr` on port `21117`

</details>

---

## Linux Host Tuning

- **Port 53 / `systemd-resolved` (Ubuntu & Debian):** Automatically handled by [`bootstrap.sh`](./bootstrap.sh) via `/etc/systemd/resolved.conf.d/99-homelab-pihole.conf` so Pi-hole can bind `:53` while keeping host DNS intact.
- **Home Assistant LAN Auto-Discovery & Bluetooth:** Host networking (`network_mode: host`) is enabled automatically on Linux via [`docker-compose.ha-host.yml`](./docker-compose.ha-host.yml). For local Bluetooth (BlueZ) devices, uncomment `/run/dbus:/run/dbus:ro` inside `docker-compose.ha-host.yml`.
- **Intel QuickSync Hardware Transcoding:** Uncomment `devices: - /dev/dri:/dev/dri` under `jellyfin` in [`docker-compose.yml`](./docker-compose.yml).
- **Optional Host Networking for Tailscale & RustDesk:** Uncomment `network_mode: host` under `tailscale` (with IP forwarding enabled via `/etc/sysctl.d/99-tailscale.conf`) or `rustdesk-hbbs` / `rustdesk-hbbr` for direct LAN IP binding and optimal NAT hole-punching.

---

## Repository Structure

```text
homelab/
├── docker-compose.yml          # 18 core services + 9 opt-in profiles, socket proxy & hardening
├── docker-compose.ha-host.yml  # Linux override: Home Assistant host networking for LAN discovery
├── setup.py                    # Guided terminal wizard, NPM/Dozzle auto-wiring, app toggles & backups
├── setup_web.py                # Local-only browser Web Setup Wizard (zero external dependencies)
├── bootstrap.sh                # 1-command Ubuntu/Debian fresh host installer
├── start.sh / start.ps1        # Convenience launchers (delegate to setup.py)
├── user-guide.html             # Offline interactive household guide & printable cheat sheet
├── technical-guide.html        # Full architecture, security model, port matrix & per-app specs
├── .env.example                # Environment template (copied to gitignored .env during setup)
├── data/                       # Pre-seeded configs (Home Assistant, Homepage, Mosquitto, Frigate, Z2M)
└── media/                      # Default local mount point for Movies & TV (customizable via MEDIA_PATH)
```

---

## Security & Backups

- **Minimal Docker Socket Surface:** Only `portainer` (auth-gated) and a read-only `docker-socket-proxy` (`POST=0`, `EXEC=0`) mount `/var/run/docker.sock`. Monitoring/dashboard apps (`homepage`, `dozzle`, `diun`, `uptime-kuma`, `beszel-agent`) connect only to the read-only proxy, and `rebel-iptv` has zero Docker socket access.
- **Fail-Closed Sensitive Ports:** Dozzle stays loopback-only (`127.0.0.1:8888`) until `setup.py` generates bcrypt auth (`data/dozzle/users.yml`, `chmod 600`); Mosquitto (`127.0.0.1:1883`) and Frigate's unauthenticated API (`127.0.0.1:5000`) are never exposed to the LAN; Zigbee2MQTT receives an auto-generated frontend auth token.
- **Secrets Stay Local:** `.env` (`0600`), backups (`0700`/`0600`), runtime databases, TLS certificates, Tailscale state, and RustDesk private keys are excluded via [`.gitignore`](./.gitignore) and never committed.
- **No Exposed Router Ports Required:** Remote access is designed around Tailscale WireGuard tunnels and key-only RustDesk (`-k _`) rather than exposing admin UIs or port `53` to the public internet.
- **One-Command Backups:** Run `python3 setup.py --backup` anytime to generate a `chmod 600` timestamped `.tar.gz` snapshot in `./backups/`. See [`technical-guide.html`](./technical-guide.html) for the full threat model and restore runbook.

---

## Contributing & Acknowledgements

Issues, improvements, and pull requests are welcome! If you adapt this stack for different hardware or add a new optional profile, feel free to open a PR.

Built on top of the incredible open-source self-hosting ecosystem — thank you to the maintainers of Home Assistant, Jellyfin, Pi-hole, Homepage, Nginx Proxy Manager, Tailscale, RustDesk, Portainer, Uptime Kuma, Beszel, Dozzle, FileBrowser, Stirling-PDF, Diun, Immich, Vaultwarden, Paperless-ngx, Frigate, Mealie, Audiobookshelf, Scrypted, Jellyseerr, and Zigbee2MQTT.
