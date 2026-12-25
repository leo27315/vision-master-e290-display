# Vision Master E290 Display

[![Firmware Build & Web Flasher](https://github.com/leo27315/vision-master-e290-display/actions/workflows/build-and-flasher.yml/badge.svg)](https://github.com/leo27315/vision-master-e290-display/actions/workflows/build-and-flasher.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![ESP32-S3](https://img.shields.io/badge/MCU-ESP32--S3-000000?logo=espressif)](https://heltec.org/project/vision-master-e290/)
[![Web Flasher](https://img.shields.io/badge/Flash-1--Click%20Web%20Flasher-0ea5e9)](https://leo27315.github.io/vision-master-e290-display/)

[English](README.md) | [简体中文](README_ZH.md)

Turn your **Heltec Vision Master E290** (ESP32-S3 + 2.9" 296×128 E-Ink) into an open-source, **Dual-Mode Desk + Pocket Phone AI Companion** — a **standalone iPhone BLE ANCS + Chinese-font AI companion screen** when you're on the go (zero Mac, zero Wi-Fi!), AND a **sub-second wireless AI coding monitor**, **GitHub Star Counter**, **Pomodoro timer**, **Meshtastic/MeshCore chat stream**, and **16-slot offline badge** at your desk — with **1-Click Browser Flashing** in 20 seconds.

| Pocket BLE AI (iPhone ANCS) | GitHub Live Stars | Flicker-Free Pomodoro | LoRa Multi-Msg Chat |
| :---: | :---: | :---: | :---: |
| ![Pocket BLE](docs/images/card-pocket-ble.png) | ![GitHub Stars](docs/images/card-github.png) | ![Pomodoro](docs/images/card-pomodoro.png) | ![Meshtastic](docs/images/card-meshtastic.png) |

---

## Why This Project? (`v3.0`)

Have a **Heltec Vision Master E290** sitting on your desk from Meshtastic / MeshCore experiments? Give it a second life — **both on your desk AND in your pocket**:

- **Pocket Phone AI Companion Mode (`v3.0`, iPhone BLE ANCS + On-Device Chinese Font + BLE GATT)**:
  - **Zero-Computer Portable Mode**: Automatically turns Wi-Fi OFF when away from home/office (or switch in 1 click from Web Studio) and runs low-power **NimBLE 2.x**!
  - **Native Apple ANCS (`E290-Pocket`)**: Pair once in iPhone **Settings → Bluetooth** (enable *Share System Notifications*). Trigger an iPhone Shortcut (via Siri / Action Button / Back Tap) to ask **Gemini / Grok / ChatGPT** or copy any reply — the answer pops onto your pocket E290 in **0.5s**, even with your phone locked!
  - **Built-in 16×16 CJK + ASCII Bitmap Font (3,865+ chars in Flash)**: Renders crisp Chinese & English natively on-device with zero companion server, auto-paginates long replies (**short-press `P`** to flip pages, **short-press `C`** to browse last 5 messages, **double-press `P`** to toggle *All* vs *AI/Social* filter, **hold `C` >1.8s** to return to Desk Wi-Fi Mode).
  - **Mobile Web BLE GATT Push ([Open Pocket Pusher](https://leo27315.github.io/vision-master-e290-display/pocket.html))**: Push unlimited-length text, photos, or QR codes directly over Bluetooth from Android Chrome or iOS Bluefy — and save straight into the 16-slot offline Flash Album!

- **Hot-Plug Dual-Protocol LoRa Auto-Bridge & Multi-Message Chat Stream (`v2.3`)**: Run `integrations/lora-auto-bridge.py` as a resident background daemon — automatically detects & bridges both **Meshtastic** and **MeshCore / WhisperOS** USB nodes within 3 seconds on hot-plug (safely ignoring standalone-UI boards or busy WebSerial ports), renders the **latest 3 messages as a chronological E-Ink chat stream**, displays a live USB status light in Web Studio, and lets you choose between **Stay-Resident** or **Auto-Return** (`30s–5m`) pop-ups.
- **On-Device 16-Slot Offline Flash Album (`LittleFS`, `v2.2`)**: Store up to **16 full 296×128 frames** (QR codes, photos, parking/camping cards, away badges) permanently in E290's built-in Flash. Flip through them **anywhere with zero Wi-Fi** by pressing `P` (or long-press `P` anytime!).
- **BLE Presence Auto-Away Badge (`v2.2`)**: Built-in ESP32-S3 BLE scanner detects your smartwatch, fitness band, or BLE beacon — automatically switches your desk E290 to your custom **Away / DND badge** (Album Slot `#0`) when you walk away, and restores your live dashboard the moment you return!
- **Pixel-Diff Adaptive Anti-Ghosting Refresh**: Compares consecutive 1-bit frames on-chip — small updates (`<12%` changed, e.g. Pomodoro timer ticks or clock) use **~0.5s flicker-free partial refresh**, while page switches / large changes automatically trigger a **crisp full refresh** (plus a full clean pass every 4 partial updates) for **zero ghosting**.
- **Built-in Developer & Maker Cards**:
  - **GitHub Live Star Counter**: Track any repository's real-time Stars, Forks, Issues & Watchers on your desk.
  - **Pomodoro Focus Timer**: Giant `MM:SS` countdown + progress bar with `<1s` partial ticks and physical `P`-button Start/Pause.
  - **AI Coding Agent Hooks (`POST /api/hook`)**: Drop-in scripts for **Claude Code**, **Cursor**, **Antigravity**, CI pipelines, and **Home Assistant**.
  - **Meshtastic Desktop Companion (`integrations/meshtastic-bridge.py`)**: Stream incoming Meshtastic channel/DM text messages (with sender & SNR) straight onto your E290.
- **Modern Web Control Studio (`http://localhost:8790`)**: Realistic 296×128 E-Ink bezel simulator, live hardware telemetry (FW, RSSI, battery mV/%, refresh diff %), interactive Todo checkboxes, drag-and-drop Floyd-Steinberg photo dithering preview, and **1-Click Wireless OTA** straight from the browser.
- **Smart Battery Endurance & Night Auto-Sleep**: Tuned to **160 MHz + 15 dBm + `WIFI_PS_MIN_MODEM`** with staggered Wi-Fi/E-Ink charge-pump power and **0 ms cached mDNS** (zero brownouts on battery!), plus configurable **Night Auto-Sleep** (`X-Force-Sleep`) and **low-battery deep-sleep guard** (`<3.42V`).
- **1-Click Browser Web Flasher & Web OTA**: Flash directly from Chrome/Edge via [Web Flasher](https://leo27315.github.io/vision-master-e290-display/), then update wirelessly anytime via the Studio or `http://<e290-ip>/update`.
- **Zero-Power Offline Badge / Camping & Parking Card**: Hold `C` (>1.8s) anywhere to launch the built-in `AGY-E290-Setup` **Captive Portal** (`http://192.168.4.1`) — freeze any Chinese/English text or phone photo at **0 mW** until woken.
- **Cross-Platform Companion Server (Docker / Linux / macOS / Windows)**: Generic `.ics` calendar URLs + Apple Calendar, generic IMAP + Apple Mail (read full email bodies with `P` button), `wttr.in` weather, and Dual Wi-Fi roaming (Home + Office).

---

## Architecture

```text
┌────────────────────────────────────┐    POST /push (Base64, <1s)    ┌──────────────────────────────────┐
│  Companion Server (Docker / Mac)   │ ─────────────────────────────▶ │  Heltec Vision Master E290 v2.0  │
│  server/e290_server.py (:8790)     │ ◀────── GET /frame.bin ─────── │  ESP32-S3 + 296×128 E-Ink        │
│  • POST /api/hook (AI Agents / HA) │      (4736 B 1-bit bitmap)     │  • ~0.5s Fast Partial Refresh    │
│  • ICS / Apple Calendar + Mail     │                                │  • Web OTA (/update) + /api/info │
│  • Web UI + CLI + CJK PIL Renderer │                                │  • Captive Portal Offline Badge  │
└────────────────────────────────────┘                                └──────────────────────────────────┘
```

---

## Quick Start

### 1. Flash the Firmware (No IDE Needed!)

**Option A — 1-Click Web Flasher (Recommended):**
1. Plug your Heltec Vision Master E290 into your computer via USB-C.
2. Open the **[1-Click Web Flasher](https://leo27315.github.io/vision-master-e290-display/)** in Chrome / Edge and click **Connect & Flash**.
3. Tap `RST` once after flashing finishes.

**Option B — Build from Source (PlatformIO):**
```bash
cd firmware
pio run -t upload
```

> **Tip**: If the serial port isn't detected, hold `P (BOOT)` → tap `RST` → release `P` after 0.5s, then flash.

### 2. Connect to Wi-Fi (Captive Portal)

1. On first boot (or hold `C` > 1.8s anytime), the E290 broadcasts an open Wi-Fi network: **`AGY-E290-Setup`**.
2. Join it from your phone or laptop — the Captive Portal pops up automatically (or open `http://192.168.4.1`).
3. Enter your **2.4 GHz Wi-Fi** credentials and your companion server URL (e.g., `http://your-host.local:8790` or LAN IP), then click **Save & Reboot**.

### 3. Run the Companion Server

**Option A — Docker Compose (Linux / NAS / Raspberry Pi / macOS / Windows):**
```bash
# Optional: set E290_ICS_URL in your shell or .env for Google/iCloud/Nextcloud calendar
docker compose up -d
```

**Option B — Python (macOS / Linux):**
```bash
pip3 install -r requirements.txt
python3 server/e290_server.py
```

Open **`http://localhost:8790`** for the live preview & web control panel.

> **macOS 15+ Note**: Allow Python in **System Settings → Privacy & Security → Local Network** so LAN devices can reach port `8790`.

---

## AI Coding Agent Notifications (Claude Code / Cursor / Antigravity)

Get a physical desktop E-Ink alert the moment your AI coding agent finishes a long task or asks for input!

### Claude Code Hook (`~/.claude/settings.json`)
```json
{
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command", "command": "/path/to/vision-master-e290-display/integrations/claude-code-hook.sh" }] }],
    "Notification": [{ "hooks": [{ "type": "command", "command": "/path/to/vision-master-e290-display/integrations/claude-code-hook.sh" }] }]
  }
}
```

### Any Script / Cursor / CI / Home Assistant
```bash
# Shell helper
./integrations/ai-notify.sh "Deploy finished! All 42 tests passed." "CI" "DONE"

# Direct Webhook POST
curl -X POST http://localhost:8790/api/hook \
  -H "Content-Type: application/json" \
  -d '{"title":"CURSOR","status":"DONE","body":"Refactor complete!\nReady for review."}'
```

---

## Physical Buttons (`C` / `P` / `RST`)

| Button | GPIO | Short Press | Long Press / Combo |
| :--- | :--- | :--- | :--- |
| **`C` (USER)** | `GPIO 21` | Cycle screens: `AI Brief → Calendar & Weather → Unread Mail → Todo → GitHub Stars → Pomodoro` | Hold `> 1.8s` to launch `AGY-E290-Setup` Captive Portal & Offline Badge |
| **`P` (BOOT)** | `GPIO 0` | Mail: open/cycle bodies; Pomodoro: Start/Pause; GitHub: refresh stars; **Offline: next Flash Album photo** | Hold `> 0.9s`: flip local Offline Flash Album anytime · Hold `P` + tap `RST`: USB download mode |
| **`RST`** | `EN` | Hardware reset | — |

### Optional Two-Way Serial Bridges (Meshtastic / MeshCore)
Display incoming messages from a USB-connected node on your E290 (with a 3-message chronological E-Ink chat stream) and send replies directly from the Web Control Studio (`http://localhost:8790`):
```bash
# Recommended: Resident Hot-Plug Auto-Bridge (auto-detects Meshtastic & MeshCore/WhisperOS!)
pip3 install pyserial meshtastic pypubsub meshcore
python3 integrations/lora-auto-bridge.py --server http://127.0.0.1:8790

# Or run single-protocol bridges individually:
python3 integrations/meshtastic-bridge.py --port /dev/cu.usbmodem2101
python3 integrations/meshcore-bridge.py --port /dev/cu.usbserial-0001
```

---

## CLI & Device Endpoints

```bash
python3 server/e290_cli.py show "Build succeeded!\n0 warnings" --title "ANTIGRAVITY" --status "DONE"
python3 server/e290_cli.py daily --city "Tokyo" --note "3 PM Design Review"
python3 server/e290_cli.py mail
python3 server/e290_cli.py todo "[x] Flash v2.0" "Ship release" --title "Today"
python3 server/e290_cli.py card --title "AWAY" --badge "BRB" --lines "Back in 10 mins" "Call 555-0100"
python3 server/e290_cli.py image /path/to/photo.png
```

**On-Device Endpoints (`http://<e290-ip>`):**
- `GET /` — Wi-Fi settings, offline badge composer, and Web OTA uploader
- `GET /api/info` — JSON telemetry (`fw`, `rssi`, `uptime_s`, `battery_mv`, `refreshes`, `fast_since_full`)
- `POST /push` — Instant Base64 (or raw 4736-byte) frame push
- `GET|POST /update` — Wireless Web OTA firmware upload (`curl -F "firmware=@firmware.bin" http://<ip>/update`)

---

## Support This Project

If this project gave your Heltec E290 a second life or saved you hours of tinkering:
- Give the repo a **⭐ Star** on GitHub — it really helps!
- Want to support ongoing development (more E-Ink boards, Home Assistant / MQTT plugins, themes)? Check out the **Sponsor** button at the top of the repository once enabled.

## Disclaimer & Radio Compliance

This firmware operates **strictly over local Wi-Fi** (the onboard SX1262 LoRa transceiver is completely unused and disabled). Optional third-party USB serial bridge scripts in `integrations/` are desktop display utilities only; users who operate external radio hardware are solely responsible for complying with local radio frequency, power, and licensing regulations.

## License

[MIT](LICENSE)
