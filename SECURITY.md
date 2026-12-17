# Security Policy

## Security Architecture

Antigravity Panel is designed from the ground up to handle local desktop credentials safely:

- **Localhost-only binding**: The HTTP server binds strictly to `127.0.0.1:8765` and is never exposed to your LAN or the internet.
- **Windows DPAPI encryption**: Saved account sessions are encrypted per-user using Windows Data Protection API (`CryptProtectData` with custom entropy) and stored under `%LOCALAPPDATA%\AntigravityProfiles\_auth_vault\<sha256-email>.dpapi`. Only the same Windows user account on the same machine can decrypt them.
- **Zero telemetry & zero background polling**: No external network requests are ever made. Local `language_server` queries run strictly over `127.0.0.1` and only when you click **Refresh** (or once automatically after switching accounts).
- **No secret logging**: Tokens, CSRF values, and credential blobs are never logged or exposed in API responses. Emails are masked in logs.
- **Process locking & graceful shutdown**: Switching accounts acquires an internal lock (`_SWITCH_LOCK`), closes Antigravity gracefully without force-killing, waits for processes to exit, and aborts the swap on timeout.

## Reporting a Vulnerability

If you discover a security vulnerability in Antigravity Panel:

1. **Do not** open a public GitHub issue with exploit details or sensitive credential traces.
2. Report it privately using GitHub **Security Advisories** (the **Security** tab -> **Report a vulnerability**) on this repository.
3. Include a clear description of the issue, reproduction steps, and potential impact.

We will acknowledge reports promptly and coordinate a fix before public disclosure.
