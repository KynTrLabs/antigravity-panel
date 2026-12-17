# Contributing to Antigravity Panel

Thank you for your interest in contributing to **Antigravity Panel**!

## Core Design Principles

Before submitting a pull request, please keep these strict project constraints in mind:

1. **Zero external dependencies**: The backend (`server.py`, `tray.py`) must use **Python 3.11+ standard library only** (`http.server`, `ctypes`, `winreg`, `unittest`, etc.). Do not add `pip` packages.
2. **Single-file, zero-CDN frontend**: `public/index.html` must remain self-contained with no external scripts, fonts, or CDN links.
3. **Localhost-only & privacy-first**: The server must only bind to `127.0.0.1`. Never introduce telemetry, outbound network calls, or background quota polling. Live quota is only read on explicit user action (`POST /api/refresh`).
4. **Never log or expose secrets**: CSRF tokens, OAuth tokens, credential blobs, and DPAPI payloads must never be logged, written to plaintext files, or returned to the UI. Mask email addresses in logs/responses.
5. **Safe account switching**: Account switching must always use graceful shutdown (no forced termination without confirmation), verify process exit before swapping, and never move or delete user workspace data.

## Local Development & Verification

```powershell
# 1. Check Python syntax
python -m py_compile server.py tray.py

# 2. Run the full unit test suite (all tests use mocks — safe to run)
python -m unittest discover -s tests
```

If you modify `public/index.html`, verify that the inline `<script>` block parses cleanly (for example, by extracting it and running `node --check`) and ensure both **English (`en`)** and **Turkish (`tr`)** translations remain complete.

## Submitting Changes

1. Fork the repository and create a feature branch (`git checkout -b feat/your-feature`).
2. Keep changes focused and add mock/unit tests for new behavior.
3. Never commit your local `config.json` or `.dpapi` files.
4. Open a Pull Request describing what changed and why.
