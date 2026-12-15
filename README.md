# Homelab — Pre-Wired Smart Home Box Docker Stack

All-in-one, pre-wired Docker Desktop / Docker Compose stack for a custom smart home box. Every service, config file, reverse-proxy rule, local DNS record, dashboard widget, VPN subnet router, private RustDesk server, and persistent data directory lives inside this single folder (`homelab/`).

> **Interactive HTML User Guide:** Open [`user-guide.html`](./user-guide.html) in any browser (works completely offline), or visit `http://<HOST_IP>:8123/local/user-guide.html` from any phone/tablet on LAN or Tailscale. Includes a plain-English **Everyday Guide** and printable cheat sheet for non-technical users, plus the full app directory and network diagram.

---

## What Is Pre-Configured Ahead of Time

1. **Pinned Shared Network (`smarthome`, `172.30.0.0/24`)** — Every core and optional container communicates by hostname (`homepage`, `homeassistant`, `jellyfin`, `iptv`, `pihole`, `uptime-kuma`, `portainer`, `nginx-proxy-manager`, `tailscale`, `hbbs`, `hbbr`, `beszel`, `dozzle`, `filebrowser`, `stirling-pdf`, `diun`, plus any enabled add-ons), with static internal IPs pinned for key network services (`pihole` at `172.30.0.53`, `nginx-proxy-manager` at `172.30.0.100`, `rustdesk-hbbs` at `172.30.0.120`, `rustdesk-hbbr` at `172.30.0.121`, `tailscale` at `172.30.0.250`).
2. **24/7 Box Hardening** — Shared Docker log rotation (`10m` × `3` files on all containers), container healthchecks, Stirling-PDF memory capping for 8 GB RAM boxes, and Home Assistant 14-day SQLite recorder retention (`data/homeassistant/configuration.yaml`).
3. **Home Assistant ↔ Nginx Proxy Manager & Tailscale** — `data/homeassistant/configuration.yaml` trusts `172.30.0.0/24` and `100.64.0.0/10` so reverse-proxied access works immediately with zero `400 Bad Request` errors, and mounts `user-guide.html` at `/local/user-guide.html`.
4. **Pi-hole v6 Local DNS (`*.home.lan`)** — Pre-wired via `FTLCONF_dns_hosts`, `FTLCONF_dns_listeningMode=ALL`, upstream DNS (`1.1.1.1;9.9.9.9`), and DNSSEC validation so all 22 core & optional hostnames resolve on both LAN and Tailscale.
5. **Tailscale Subnet Router (+ Optional Exit Node)** — Runs cross-platform in kernel TUN mode (`TS_USERSPACE=false`) to advertise `172.30.0.0/24` and your home LAN subnet (`TS_ROUTES`) so existing `HOST_IP`, `*.home.lan`, Pi-hole, and RustDesk work remotely with zero router port forwarding.
6. **Private Encrypted RustDesk Server (`hbbs` + `hbbr`)** — Enforces key-only encryption (`-k _`) over LAN and Tailscale with zero public port forwarding required, sharing a persistent keypair in `./data/rustdesk/`.
7. **Homepage Dashboard + Live Widgets** — Pre-configured `data/homepage/*.yaml` + Docker labels auto-discover all active core and optional services (organized across **Smart Home**, **Media**, **Tools & Files**, **Remote Access**, and **Infrastructure**), display live CPU/RAM/status badges, and connect the **Pi-hole v6** and **Nginx Proxy Manager** API widgets out of the box.
8. **Single-Source OS-Agnostic Automation (`setup.py` + `setup_web.py` + `bootstrap.sh`)** — Available as both a **browser Web UI** (`python3 setup.py --web`) and a **terminal wizard** (`python3 setup.py`), plus a 1-command Ubuntu/Debian NUC installer (`bootstrap.sh`). Automatically rotates Nginx Proxy Manager's default `admin@example.com` / `changeme` credentials on first boot, registers all 12 core + enabled optional WebSocket proxy hosts (idempotent), prints Tailscale, RustDesk, and FileBrowser details, and supports `--apps` and `--backup` (`start.sh` and `start.ps1` delegate straight to `setup.py`).

---

## Services, Ports & Domains

| Service | Image | Direct URL / Ports | Reverse Proxy / DNS (`*.home.lan`) | Static `smarthome` IP |
| :--- | :--- | :--- | :--- | :--- |
| **Homepage** | `ghcr.io/gethomepage/homepage:latest` | `http://<HOST_IP>:3000` | `http://home.home.lan` | auto |
| **Home Assistant** | `ghcr.io/home-assistant/home-assistant:stable` | `http://<HOST_IP>:8123` | `http://ha.home.lan` | auto |
| **Jellyfin** | `jellyfin/jellyfin:latest` | `http://<HOST_IP>:8096` | `http://jellyfin.home.lan` | auto |
| **Rebel IPTV** | `rebeliptv/iptv:latest` | `http://<HOST_IP>:8080` | `http://iptv.home.lan` | auto (`iptv`) |
| **Portainer CE** | `portainer/portainer-ce:lts` | `https://<HOST_IP>:9443` | `http://portainer.home.lan` | auto |
| **Nginx Proxy Manager** | `jc21/nginx-proxy-manager:latest` | `http://<HOST_IP>:81` (`80`/`443`) | `http://proxy.home.lan` | `172.30.0.100` |
| **Uptime Kuma v2** | `louislam/uptime-kuma:2` | `http://<HOST_IP>:3001` | `http://uptime.home.lan` | auto |
| **Pi-hole v6** | `pihole/pihole:latest` | `http://<HOST_IP>:8053/admin` (`53`) | `http://pihole.home.lan/admin` | `172.30.0.53` |
| **Tailscale** | `tailscale/tailscale:latest` | Tailnet Mesh / Subnet Router | Tailscale Admin Console | `172.30.0.250` |
| **RustDesk ID (`hbbs`)** | `rustdesk/rustdesk-server:latest` | TCP `21115`, `21116`; UDP `21116` | `rustdesk.home.lan` | `172.30.0.120` |
| **RustDesk Relay (`hbbr`)** | `rustdesk/rustdesk-server:latest` | TCP `21117` | `rustdesk.home.lan` | `172.30.0.121` |
| **FileBrowser** | `filebrowser/filebrowser:latest` | `http://<HOST_IP>:8085` | `http://files.home.lan` | auto |
| **Stirling-PDF** | `stirlingtools/stirling-pdf:latest` | `http://<HOST_IP>:8086` | `http://pdf.home.lan` | auto |
| **Beszel Hub** | `henrygd/beszel:latest` | `http://<HOST_IP>:8090` | `http://metrics.home.lan` | auto |
| **Beszel Agent** | `henrygd/beszel-agent:latest` | Unix socket (`/beszel_socket/beszel.sock`) | Host telemetry collector | `host` |
| **Dozzle** | `amir20/dozzle:latest` | `http://<HOST_IP>:8888` | `http://logs.home.lan` | auto |
| **Diun** | `crazymax/diun:latest` | Background watcher (`0 8 * * *`) | Image update notifier | auto |

### Optional Add-On Profiles (OFF by Default — 0 MB RAM Until Enabled)

All 9 optional stacks are pre-wired in `docker-compose.yml` using Docker Compose `profiles:` (controlled by `COMPOSE_PROFILES` in `.env`). Enable or disable auto-start anytime with **`python3 setup.py --apps`**—and once enabled, you can also start/stop individual containers with one click in **Portainer**.

| Profile | App | Direct URL / Ports | Reverse Proxy (`*.home.lan`) | Approx. RAM |
| :--- | :--- | :--- | :--- | :--- |
| `vaultwarden` | **Vaultwarden** *(Bitwarden)* | `http://<HOST_IP>:8222` *(needs HTTPS for login)* | `http://vault.home.lan` | ~30 MB |
| `mealie` | **Mealie** *(Recipes)* | `http://<HOST_IP>:9925` | `http://recipes.home.lan` | ~120 MB |
| `audiobookshelf` | **Audiobookshelf** | `http://<HOST_IP>:13378` | `http://books.home.lan` | ~80 MB |
| `jellyseerr` | **Jellyseerr** *(Media Requests)* | `http://<HOST_IP>:5055` | `http://requests.home.lan` | ~120 MB |
| `paperless` | **Paperless-ngx** *(OCR Docs)* | `http://<HOST_IP>:8010` | `http://docs.home.lan` | ~400 MB |
| `zigbee` | **Mosquitto + Zigbee2MQTT** | `http://<HOST_IP>:8081` (`1883` MQTT) | `http://zigbee.home.lan` | ~90 MB |
| `scrypted` | **Scrypted** *(HomeKit Cameras)* | `https://<HOST_IP>:10443` (`11080` HTTP) | `http://scrypted.home.lan` | ~150 MB |
| `immich` | **Immich Photos** *(4 cont.)* | `http://<HOST_IP>:2283` | `http://photos.home.lan` | ~1.5–2 GB |
| `frigate` | **Frigate NVR** *(+ Mosquitto)* | `http://<HOST_IP>:5000` (`8971`, `8554`, `8555`) | `http://cameras.home.lan` | ~0.5–1.5 GB |

---

## Quick Start

### Option A: Fresh Linux Box / Intel NUC over SSH (1-Command Bootstrap — Recommended!)

On a brand-new Ubuntu or Debian mini-PC (with zero Docker/Git pre-installed):

1. **SSH into your NUC from your laptop with a secure local tunnel:**
   ```bash
   ssh -L 8765:127.0.0.1:8765 user@<NUC-IP>
   ```
2. **Run the 1-command bootstrap** (installs Docker + Compose, frees Port 53 from `systemd-resolved`, enables IP forwarding for Tailscale, clones `jackcreager/homelab` into `~/homelab`, and launches the Web Setup Wizard):
   ```bash
   curl -fsSL https://raw.githubusercontent.com/jackcreager/homelab/main/bootstrap.sh | bash -s -- --web
   ```
3. **Open [`http://127.0.0.1:8765`](http://127.0.0.1:8765) in your laptop's browser** — configure your LAN IP, passwords, Tailscale key, and optional apps over the encrypted SSH tunnel, then click **Save, Launch & Auto-Wire**!

*(Prefer pure terminal over SSH without port forwarding? Run `bootstrap.sh` without `--web`, then `cd ~/homelab && python3 setup.py`. Or for direct trusted-LAN web access: `python3 setup.py --web --host 0.0.0.0 --no-browser`.)*

### Option B: Local Guided Setup Wizard (macOS, Linux & Windows)

Requires only Python 3 (zero external packages). Available in **both Web UI and Terminal modes** — auto-detects your timezone, LAN IP, subnet CIDR, and Docker Compose setup, lets you toggle optional add-on apps with a live 8 GB RAM estimator, generates `.env`, launches containers, rotates NPM defaults, wires proxies, and prints your Tailscale, RustDesk, and FileBrowser details:

- **Web Setup Wizard (opens in your browser at `http://127.0.0.1:8765`):**
  - macOS / Linux: `python3 setup.py --web` *(or `python3 setup_web.py`)*
  - Windows: `python setup.py --web` *(or `python setup_web.py`)*
- **Terminal Setup Wizard:**
  - macOS / Linux: `python3 setup.py`
  - Windows: `python setup.py`

Useful flags:
- `python3 setup.py --web` — Launch the local-only browser Web Setup Wizard (`--host 127.0.0.1`, `--port 8765`, `--no-browser`).
- `python3 setup.py --apps` — Interactively toggle optional add-on apps (`COMPOSE_PROFILES`) on/off and apply immediately.
- `python3 setup.py --configure-only` — Walk through `.env` setup & optional apps without launching containers yet.
- `python3 setup.py --connect-only` — Auto-rotate default NPM credentials if needed, re-wire proxy hosts (core + enabled profiles), and print live Tailscale, RustDesk & FileBrowser info.
- `python3 setup.py --backup` — Create a timestamped `.tar.gz` backup of `.env`, `docker-compose.yml`, and `./data/` (excluding Jellyfin cache) in `./backups/`.

### Option C: Manual Setup

1. **Edit `.env`** *(copy from `.env.example` if needed)*
   - Set `TZ` to your timezone
   - Set `HOST_IP` to `127.0.0.1` (for local testing) or your box's static LAN IP (e.g., `192.168.1.50`)
   - Change `PIHOLE_PASSWORD`
   - Point `MEDIA_PATH` to your Movies/TV folder
   - Configure Tailscale:
     - Paste a reusable `TS_AUTHKEY` from [Tailscale Admin → Keys](https://login.tailscale.com/admin/settings/keys) *(or leave blank to authenticate interactively via `docker logs tailscale`)*
     - Set `TS_ROUTES=172.30.0.0/24,192.168.1.0/24` *(replace `192.168.1.0/24` with your actual home LAN CIDR)*
     - Optional: set `TS_EXTRA_ARGS=--advertise-exit-node` to route internet traffic through your home box while away

2. **Launch & auto-connect everything**
   - **macOS / Linux:** `./start.sh`
   - **Windows (PowerShell):** `.\start.ps1`

3. **Open your dashboard**
   Visit **`http://<HOST_IP>:3000`** (or `http://home.home.lan` once your device/router/Tailscale uses Pi-hole DNS).

---

## Tailscale Remote Access & Pi-hole Split DNS

1. **Approve Subnet Routes (and optional Exit Node)**
   Open the [Tailscale Admin Console → Machines](https://login.tailscale.com/admin/machines), click `...` on `smart-home-box` → **Edit route settings**, and approve:
   - `172.30.0.0/24` (Docker `smarthome` network)
   - Your home LAN subnet (e.g. `192.168.1.0/24`), if added to `TS_ROUTES`
   - **Use as exit node** *(only if you enabled `--advertise-exit-node`)*
2. **Use Pi-hole & `*.home.lan` over Tailscale**
   In [Tailscale Admin → DNS](https://login.tailscale.com/admin/dns):
   - Add a **Nameserver** pointing to your box's LAN `HOST_IP` (if LAN route is approved) or `172.30.0.53` (works even on Docker Desktop!).
   - Either enable **Override local DNS** (for ad-blocking everywhere) or restrict it to `home.lan` (Split DNS for `*.home.lan` only).

---

## RustDesk Private Client Setup (LAN & Tailscale)

RustDesk runs with `-k _` (strict encrypted-only mode) and requires **no router port forwarding** when used over your LAN and Tailscale.

1. Run `./start.sh` (or `cat ./data/rustdesk/id_ed25519.pub`) to get your server's **Public Key**.
2. On each RustDesk desktop/mobile client, open **Settings → Network → ID/Relay Server**:
   - **ID Server**: `<HOST_IP>` *(e.g. `192.168.1.50`), `rustdesk.home.lan` (with Pi-hole DNS), or `172.30.0.120` (direct over Tailscale `172.30.0.0/24`)*
   - **Relay Server**: leave blank *(auto-advertised by `hbbs`)*, or enter the same host (`172.30.0.121` if using direct Docker subnet IPs)
   - **Key**: paste the contents of `./data/rustdesk/id_ed25519.pub`

---

## Final 2-Minute In-App Connections (After Creating Your First Accounts)

Because Jellyfin, Portainer, Home Assistant, and Uptime Kuma generate private credentials only after you create your personal admin account on first visit:

1. **Connect Rebel IPTV → Jellyfin Live TV**:
   In Jellyfin Admin Dashboard → **Live TV**:
   - **Tuner Devices** → `+` → **HDHomeRun** → `http://iptv:8080` *(or **M3U Tuner** → `http://iptv:8080/playlist`)*
   - **TV Guide Data Providers** → `+` → **XMLTV** → `http://iptv:8080/epg.xml`
   *(If you enable an API key in Rebel IPTV under Settings → Security, append `?key=YOUR_KEY`.)*
2. **Add Uptime Kuma Monitors** (`http://<HOST_IP>:3001`):
   - **HTTP(s) monitors**:
     - `http://homepage:3000`
     - `http://homeassistant:8123`
     - `http://jellyfin:8096/health`
     - `http://iptv:8080`
     - `http://filebrowser:80`
     - `http://stirling-pdf:8080/api/v1/info/status`
     - `http://beszel:8090`
     - `http://dozzle:8080`
     - `http://pihole:80/admin`
     - `http://nginx-proxy-manager:81/api/`
     - `http://portainer:9000/api/status`
   - **TCP Port monitors**:
     - `rustdesk-hbbs` port `21116`
     - `rustdesk-hbbr` port `21117`
3. **Pair Beszel Local Agent** (`http://<HOST_IP>:8090`):
   Create your Beszel login → **Add System** → set **Host / IP** to `/beszel_socket/beszel.sock` → paste the generated `KEY` and `TOKEN` into `BESZEL_KEY` / `BESZEL_TOKEN` in `.env`, then run `docker compose up -d`.
4. **FileBrowser First-Boot Password** (`http://<HOST_IP>:8085`):
   Log in as `admin` with the generated password printed by `setup.py` (or `docker logs filebrowser`), then change it under **Settings**.
5. **Nginx Proxy Manager Login** (`http://<HOST_IP>:81`):
   If you set a custom `NPM_EMAIL` / `NPM_PASSWORD` in `.env` during `setup.py`, NPM's default `admin@example.com` / `changeme` login is rotated automatically on first boot so both NPM and the Homepage widget stay secured.
6. **Portainer First-Boot Window** (`https://<HOST_IP>:9443`):
   Portainer locks its initial admin creation screen after 5 minutes for security—if it times out before you visit it, simply run `docker compose restart portainer`.
7. **Optional Extra Homepage Widgets & Diun Alerts**:
   Paste your `PORTAINER_API_KEY`, `JELLYFIN_API_KEY`, `HA_LONG_LIVED_TOKEN`, `UPTIME_KUMA_SLUG`, `TS_API_KEY` / `TS_DEVICE_ID`, `BESZEL_EMAIL` / `BESZEL_PASSWORD`, or `DIUN_DISCORD_WEBHOOK` / `DIUN_NTFY_TOPIC` into `.env`, uncomment their matching lines in `docker-compose.yml`, and run `docker compose up -d`.

---

## Linux Smart Home Box Notes

- **Pi-hole Port 53 on Ubuntu/Debian**: Handled automatically by `bootstrap.sh` (which disables `systemd-resolved`'s stub listener via `/etc/systemd/resolved.conf.d/99-homelab-pihole.conf` while keeping host DNS working).
- **Home Assistant LAN Auto-Discovery (Matter / HomeKit / mDNS)**: Uncomment `network_mode: host` (and comment out `ports:` and `networks:`) under `homeassistant` in `docker-compose.yml`.
- **Tailscale Direct Host IP (Linux Optional)**: Uncomment `network_mode: host` (and comment out `networks:` and `sysctls:`) under `tailscale` in `docker-compose.yml`, then enable IP forwarding on the host via `/etc/sysctl.d/99-tailscale.conf`.
- **RustDesk Best Direct NAT Hole-Punching (Linux Optional)**: Uncomment `network_mode: host` (and comment out `ports:` and `networks:`) under both `rustdesk-hbbs` and `rustdesk-hbbr`.
- **Intel i5 NUC (8 GB RAM) Hardware Acceleration**: All 17 containers idle around ~1.8–2.5 GB RAM. Uncomment `devices: - /dev/dri:/dev/dri` under `jellyfin` in `docker-compose.yml` to enable Intel QuickSync hardware transcoding.
