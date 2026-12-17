# Antigravity Panel

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?logo=windows&logoColor=white)](#requirements)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-10B981)](#architecture)
[![Privacy: Localhost Only](https://img.shields.io/badge/Network-127.0.0.1%20Only-4F7CFF)](#privacy--security-architecture)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B)](LICENSE)

> **Language:** **English** | [Türkçe (README.tr.md)](README.tr.md)

**Antigravity Panel** is a lightweight, **zero-dependency Python 3.11 Windows system tray manager** for **Google Antigravity** multi-account switching and live **5-hour & weekly quota tracking**.

Switch between multiple Google Antigravity accounts in seconds **without moving, copying, or touching your workspace data** (conversations, projects, extensions, or IDE state). Everything runs quietly in your Windows system tray with a clean local web dashboard (`http://127.0.0.1:8765`) featuring built-in **English / Turkish (EN / TR)** UI switching.

---

## Key Features

- **Credential-Only Account Switching**: Swaps only the Windows Credential Manager unified session (`gemini:antigravity-unified`) using a per-user **Windows DPAPI encrypted vault**. Your conversations, brain artifacts, extensions, and projects stay untouched in place.
- **Live 5-Hour & Weekly Quota Tracking**: Reads live model-level 5-hour quotas and brand-level weekly limits (**Gemini** and **Claude & GPT**) directly from Antigravity's local `language_server` on `127.0.0.1` — **only when you click Refresh**.
- **Smart Next-Account Recommendation**: Highlights the best ready account for Gemini and Claude based on remaining quota and elapsed reset timers.
- **Graceful Shutdown & Safe Swap**: Takes a live quota snapshot → gracefully closes Antigravity (no forced `/F` kill) → waits up to 15s for processes/locks to clear → swaps credentials under lock (`_SWITCH_LOCK`) → relaunches Antigravity. Aborts safely on timeout.
- **Native Windows System Tray**: Built with pure `ctypes` (`Shell_NotifyIconW`), single-instance mutex, quick account switching directly from the tray menu, low RAM footprint, and optional Windows Startup autostart (`HKCU\...\Run`).
- **Card & Compact Views + Reset Notifications**: Switch between detailed quota cards and a compact table view, with optional browser desktop notifications when a 5-hour or weekly countdown hits zero.
- **Zero Dependencies & Zero CDN**: Pure Python 3.11 standard library backend + single-file HTML/CSS/JS frontend with built-in **EN / TR** toggle.

---

## Privacy & Security Architecture

Antigravity Panel is engineered with strict local-only security boundaries:

| Security Layer | Implementation |
| --- | --- |
| **Network Surface** | Binds strictly to `127.0.0.1:8765`. Never exposed to LAN or the internet. |
| **Telemetry & Polling** | **Zero telemetry, zero external requests, zero background polling.** Live quota is read only when you click **Refresh** (plus a single one-shot read after switching accounts). |
| **Credential Storage** | Per-account sessions are encrypted via **Windows DPAPI** (`CryptProtectData` with custom entropy) under `%LOCALAPPDATA%\AntigravityProfiles\_auth_vault\<sha256-email>.dpapi`. Only your Windows user account on your machine can decrypt them. |
| **Secret Hygiene** | CSRF tokens, OAuth tokens, and credential blobs are never logged, written in plaintext, or exposed to the browser. Email addresses are masked in logs. |
| **Safe Concurrency** | Account switching and initial backups acquire `_SWITCH_LOCK` and block tray exit while an operation is active. |

See [SECURITY.md](SECURITY.md) for full details and vulnerability reporting.

---

## Requirements

- **OS**: Windows 10 or Windows 11
- **Python**: Python 3.11 or newer (with `pythonw.exe` included in the standard Windows installer)
- **App**: Google Antigravity Desktop installed

No `pip install` or virtual environment is required.

---

## Quick Start

1. **Clone or download** this repository:
   ```powershell
   git clone https://github.com/KynTr4/antigravity-panel.git
   cd antigravity-panel
   ```

2. **Launch the panel**:
   - Double-click **`start.bat`**, or run from PowerShell:
     ```powershell
     pythonw server.py --tray --open
     ```
   - The panel starts quietly in your **Windows system tray** and opens `http://127.0.0.1:8765` in your default browser.
   - `config.json` is created automatically on first run (see [config.example.json](config.example.json) for the schema).

3. **Add & switch accounts**:
   - Click **Refresh** to capture the active account's live quota and save its encrypted session to the DPAPI vault.
   - Click **+ New Profile** to add another account, then click **Switch & Open** (or **Snapshot, Close & Switch** if Antigravity is running) to sign in with your second Google account.
   - Once both sessions are stored in the local DPAPI vault, switching back and forth takes seconds — without moving any workspace files.

4. **Optional: Start with Windows**:
   - Open **Settings** in the dashboard (or right-click the system tray icon) and enable **Start panel automatically in the system tray on Windows startup**.

---

## Architecture

```text
antigravity-panel/
├── server.py               # Local HTTP API (127.0.0.1:8765), DPAPI vault, graceful switch, local quota reader
├── tray.py                 # Native Win32 system tray (ctypes Shell_NotifyIconW), single-instance mutex, autostart
├── start.bat               # One-click launcher (runs pythonw server.py --tray --open)
├── public/
│   └── index.html          # Single-file, zero-CDN dashboard UI with built-in EN / TR i18n
├── assets/
│   └── panel.ico           # System tray & window icon
├── config.example.json     # Clean example configuration (local config.json is gitignored)
└── tests/                  # Mocked unittest suite (account switch, graceful close, tray, locking, weekly limits)
```

### How Local Quota Reading Works
When you click **Refresh** (`POST /api/refresh`), `server.py` queries Antigravity's local `language_server` on `127.0.0.1` using two read-only RPC endpoints:
- `/exa.language_server_pb.LanguageServerService/GetUserStatus` — model-level 5-hour quotas (`clientModelConfigs[].quotaInfo`)
- `/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary` — brand-level weekly & 5-hour quota buckets (`gemini`, `claude`)

### Running Tests

All tests use mocks and never read or modify your real credentials or Antigravity processes:

```powershell
python -m py_compile server.py tray.py
python -m unittest discover -s tests
```

---

## FAQ

**Does switching accounts delete or move my conversations and projects?**
No. Antigravity Panel only swaps the single unified login credential in Windows Credential Manager (`gemini:antigravity-unified`). Your `%APPDATA%\Antigravity` and `%USERPROFILE%\.gemini\antigravity` folders remain untouched.

**Why does it say "Antigravity closed — showing last snapshot"?**
Because Antigravity Panel never makes external API calls to Google. Live quota can only be read from Antigravity's local `language_server` while Antigravity is running. When closed, the panel displays the last saved snapshot and automatically estimates refreshed 5-hour windows once their countdown reaches zero.

**How do I switch between English and Turkish?**
The UI automatically detects your browser language (Turkish browsers default to TR; all others default to EN). You can switch anytime using the **EN / TR** button in the top-right header bar.

**How do I completely exit the panel?**
Right-click the **Antigravity Panel** icon in the Windows system tray and select **Exit**.

---

## Disclaimer

Antigravity Panel is an **independent, open-source local utility** created for personal convenience and workflow management. It is **not affiliated with, endorsed by, or officially connected to Google LLC** or the Google Antigravity team. All product names, trademarks, and registered trademarks are the property of their respective owners.

---

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 **KynTrLabs** (`KynTr4`).
