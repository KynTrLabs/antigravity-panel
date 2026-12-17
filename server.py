#!/usr/bin/env python3
"""
Antigravity Hesap & Kota Paneli - Yerel (127.0.0.1) Backend
Sıfır dış bağımlılık (Python 3.11 standart kütüphanesi).
"""

import ctypes
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import tray

HOST = "127.0.0.1"
PORT = int(os.environ.get("AG_PANEL_PORT", "8765"))

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_DIR = BASE_DIR / "public"
CONFIG_PATH = BASE_DIR / "config.json"

DEFAULT_ANTIGRAVITY_EXE = os.path.expandvars(
    r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe"
)
DEFAULT_EXTENSIONS_DIR = os.path.expandvars(r"%USERPROFILE%\.antigravity\extensions")
DEFAULT_PROFILES_ROOT = os.path.expandvars(r"%LOCALAPPDATA%\AntigravityProfiles")

LIVE_APPDATA = Path(os.path.expandvars(r"%APPDATA%\Antigravity"))
LIVE_GEMINI = Path(os.path.expandvars(r"%USERPROFILE%\.gemini\antigravity"))
LIVE_UNIFIED_SESSION = Path(
    os.path.expandvars(r"%USERPROFILE%\.gemini\antigravity-unified-session")
)
LIVE_DAEMON_DIR = LIVE_GEMINI / "daemon"
LANGUAGE_SERVER_GET_USER_STATUS = (
    "/exa.language_server_pb.LanguageServerService/GetUserStatus"
)
LANGUAGE_SERVER_QUOTA_SUMMARY = (
    "/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
)

# ---------------------------------------------------------------------------
# Antigravity Unified Sign-In (Windows Credential Manager + DPAPI vault)
# ---------------------------------------------------------------------------
# Antigravity 2.x keeps the signed-in Google account in Windows Credential
# Manager under a single fixed target ("gemini:antigravity-unified"). It is
# NOT stored inside %APPDATA%\Antigravity or .gemini\antigravity. Those folders
# hold the shared work data (conversations, brain, projects, UI state).
#
# Therefore account switching must only swap this credential. We keep one
# DPAPI-encrypted copy per account in profiles_root/_auth_vault so switching
# back and forth restores the saved login without touching any work data.

UNIFIED_CRED_TARGET = "gemini:antigravity-unified"
UNIFIED_CRED_TYPE_GENERIC = 1
UNIFIED_CRED_PERSIST_LOCAL_MACHINE = 2
_AUTH_VAULT_DIRNAME = "_auth_vault"
_DPAPI_ENTROPY = b"antigravity-panel-auth-vault-v1"
_EMAIL_SIMPLE_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_WIN = os.name == "nt"

if _WIN:
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_byte)),
        ]


def credential_blob_email(blob: bytes) -> str | None:
    """Extract only the account email from a unified credential JSON blob."""
    if not blob:
        return None
    encodings = ["utf-8", "utf-16-le"]
    if blob.startswith(b"\xff\xfe") or blob.startswith(b"\xfe\xff"):
        encodings.insert(0, "utf-16")
    for enc in encodings:
        try:
            text = blob.decode(enc).lstrip("\ufeff")
        except UnicodeDecodeError:
            continue
        if "{" not in text:
            continue
        try:
            obj = json.loads(text)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        email = obj.get("id_token_email") or obj.get("email")
        if not email and isinstance(obj.get("token"), dict):
            email = obj["token"].get("id_token_email")
        if isinstance(email, str) and _EMAIL_SIMPLE_RE.match(email.strip()):
            return email.strip()
    return None


def _win_read_credential(target: str = UNIFIED_CRED_TARGET) -> dict | None:
    """Read a generic credential from Windows Credential Manager (read-only)."""
    if not _WIN:
        return None
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
        ]
        advapi32.CredReadW.restype = wintypes.BOOL
        advapi32.CredFree.argtypes = [ctypes.c_void_p]
        pcred = ctypes.POINTER(_CREDENTIALW)()
        if not advapi32.CredReadW(target, UNIFIED_CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
            return None
        try:
            c = pcred.contents
            size = int(c.CredentialBlobSize)
            blob = ctypes.string_at(c.CredentialBlob, size) if (c.CredentialBlob and size) else b""
            return {
                "blob": blob,
                "username": c.UserName or "",
                "persist": int(c.Persist),
            }
        finally:
            advapi32.CredFree(pcred)
    except Exception:
        return None


def _win_write_credential(
    target: str, blob: bytes, username: str = "antigravity-unified"
) -> None:
    """Write a generic credential to Windows Credential Manager."""
    if not _WIN:
        raise RuntimeError("Windows kimlik bilgisi deposu yalnızca Windows'ta kullanılabilir.")
    if not blob:
        raise RuntimeError("Boş kimlik bilgisi yazılamaz.")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    buf = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIALW()
    ctypes.memset(ctypes.byref(cred), 0, ctypes.sizeof(cred))
    cred.Flags = 0
    cred.Type = UNIFIED_CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Comment = None
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))
    cred.Persist = UNIFIED_CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = username or "antigravity-unified"
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise RuntimeError(
            f"Windows kimlik bilgisi yazılamadı (hata {ctypes.get_last_error()})."
        )


def _win_delete_credential(target: str = UNIFIED_CRED_TARGET) -> bool:
    """Delete a generic credential. Returns False when it was already absent."""
    if not _WIN:
        return False
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    if advapi32.CredDeleteW(target, UNIFIED_CRED_TYPE_GENERIC, 0):
        return True
    err = ctypes.get_last_error()
    if err == 1168:  # ERROR_NOT_FOUND
        return False
    raise RuntimeError(f"Windows kimlik bilgisi silinemedi (hata {err}).")


def _dpapi_blob(data: bytes) -> tuple["_DATA_BLOB", ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB()
    blob.cbData = len(data)
    blob.pbData = ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))
    return blob, buf


def _dpapi_protect(data: bytes) -> bytes:
    if not _WIN:
        raise RuntimeError("DPAPI yalnızca Windows'ta kullanılabilir.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_blob, _in_buf = _dpapi_blob(data)
    ent_blob, _ent_buf = _dpapi_blob(_DPAPI_ENTROPY)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, ctypes.byref(ent_blob), None, None, 0x1, ctypes.byref(out_blob)
    )
    if not ok:
        raise RuntimeError(f"DPAPI şifreleme hatası (hata {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    if not _WIN:
        raise RuntimeError("DPAPI yalnızca Windows'ta kullanılabilir.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_blob, _in_buf = _dpapi_blob(data)
    ent_blob, _ent_buf = _dpapi_blob(_DPAPI_ENTROPY)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, ctypes.byref(ent_blob), None, None, 0x1, ctypes.byref(out_blob)
    )
    if not ok:
        raise RuntimeError(f"DPAPI çözme hatası (hata {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _auth_vault_dir(cfg: dict) -> Path:
    return Path(cfg["profiles_root"]) / _AUTH_VAULT_DIRNAME


def _vault_file(cfg: dict, email: str) -> Path:
    key = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:32]
    return _auth_vault_dir(cfg) / f"{key}.dpapi"


def vault_save_credential(cfg: dict, email: str, blob: bytes) -> bool:
    """Persist a unified credential blob DPAPI-encrypted, keyed by account email."""
    if not _WIN or not email or not blob:
        return False
    path = _vault_file(cfg, email)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = vault_load_credential(cfg, email)
    if existing == blob:
        return True
    protected = _dpapi_protect(blob)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(protected)
    os.replace(tmp, path)
    return True


def vault_load_credential(cfg: dict, email: str) -> bytes | None:
    if not _WIN or not email:
        return None
    path = _vault_file(cfg, email)
    if not path.exists():
        return None
    try:
        return _dpapi_unprotect(path.read_bytes())
    except Exception:
        return None


def vault_has_credential(cfg: dict, email: str) -> bool:
    if not email:
        return False
    return _vault_file(cfg, email).exists()


def vault_delete_credential(cfg: dict, email: str | None) -> bool:
    """Remove a DPAPI-encrypted credential blob from the local vault."""
    if not email:
        return False
    path = _vault_file(cfg, email)
    try:
        if path.exists():
            path.unlink()
            return True
    except OSError:
        pass
    return False


def get_live_unified_account() -> dict:
    """Safe, read-only account info (no token bytes) from the live credential."""
    cred = _win_read_credential(UNIFIED_CRED_TARGET)
    if not cred:
        return {"present": False, "email": None}
    email = credential_blob_email(cred.get("blob") or b"")
    return {"present": True, "email": email}


def _find_profile(cfg: dict, profile_id: str | None) -> dict | None:
    return next((p for p in cfg.get("profiles", []) if p.get("id") == profile_id), None)


def _quota_cache(cfg: dict) -> dict:
    qc = cfg.get("quota_cache")
    if not isinstance(qc, dict):
        qc = {}
        cfg["quota_cache"] = qc
    return qc


def cache_quota_snapshot(cfg: dict, email: str | None, snapshot: dict | None) -> None:
    if not email or not isinstance(snapshot, dict):
        return
    _quota_cache(cfg)[email.strip().lower()] = snapshot


def sync_active_credential(cfg: dict, fallback_email: str | None = None) -> dict:
    """
    Keep the credential vault and the active profile's account_email in sync
    with the real unified sign-in. Returns only non-secret metadata.
    """
    cred = _win_read_credential(UNIFIED_CRED_TARGET)
    blob = (cred or {}).get("blob") or b""
    email = credential_blob_email(blob) if blob else None
    present = cred is not None
    if not email and fallback_email:
        email = fallback_email.strip() or None
    active = _find_profile(cfg, cfg.get("active_profile_id"))
    changed = False
    if email and blob:
        try:
            vault_save_credential(cfg, email, blob)
        except Exception:
            pass
    if active is not None:
        lq = active.get("live_quota")
        if isinstance(lq, dict) and lq.get("account_email"):
            cache_quota_snapshot(cfg, lq.get("account_email"), lq)
        if email:
            bound_email = (active.get("account_email") or "").strip() or None
            if bound_email and bound_email.lower() != email.lower():
                # The signed-in account changed while this profile was active.
                # Never overwrite the old account binding: keep it safe on its
                # profile and follow the live account to the profile that
                # already represents it, or to the only empty profile.
                target = next(
                    (
                        p
                        for p in cfg.get("profiles", [])
                        if (p.get("account_email") or "").strip().lower() == email.lower()
                    ),
                    None,
                )
                if target is None:
                    empty = [
                        p
                        for p in cfg.get("profiles", [])
                        if not (p.get("account_email") or "").strip()
                    ]
                    if len(empty) == 1:
                        target = empty[0]
                if target is not None and target.get("id") != active.get("id"):
                    cfg["active_profile_id"] = target["id"]
                    active = target
                    changed = True
                    bound_email = (active.get("account_email") or "").strip() or None
            if not bound_email:
                active["account_email"] = email
                active["account_bound_at"] = now_iso()
                changed = True
            current_lq = active.get("live_quota")
            lq_email = (
                current_lq.get("account_email") if isinstance(current_lq, dict) else None
            )
            if lq_email and lq_email.strip().lower() != email.lower():
                cached = _quota_cache(cfg).get(email.lower())
                new_lq = cached if isinstance(cached, dict) else None
                if active.get("live_quota") != new_lq:
                    active["live_quota"] = new_lq
                    changed = True
    if changed:
        save_config(cfg)
    return {"present": present, "email": email, "changed": changed}


def _record_live_weekly_limits(profile: dict, snapshot: dict | None) -> None:
    """Persist per-brand weekly limits from a live snapshot on the profile."""
    if not isinstance(snapshot, dict):
        return
    synced_raw = snapshot.get("last_synced_at") or ""
    wl = profile.get("weekly_limits")
    if not isinstance(wl, dict):
        wl = {}

    # Preferred source: RetrieveUserQuotaSummary buckets from the local daemon.
    direct = snapshot.get("weekly_limits")
    if isinstance(direct, dict):
        changed = False
        for brand_key in ("gemini", "claude"):
            entry = direct.get(brand_key)
            if not isinstance(entry, dict):
                continue
            percent = entry.get("percent")
            reset_at = entry.get("reset_at")
            if percent is None and not reset_at:
                continue
            wl[brand_key] = {
                "percent": percent,
                "reset_at": reset_at,
                "source": "live",
                "synced_at": synced_raw or now_iso(),
            }
            changed = True
        if changed:
            profile["weekly_limits"] = wl
        return

    # Fallback: infer weekly pools from GetUserStatus (>6h reset window).
    pools = snapshot.get("pools")
    if not isinstance(pools, list):
        return
    try:
        synced_dt = (
            datetime.datetime.fromisoformat(synced_raw.replace("Z", "+00:00"))
            if synced_raw
            else datetime.datetime.now(datetime.timezone.utc)
        )
        if synced_dt.tzinfo is None:
            synced_dt = synced_dt.astimezone()
    except ValueError:
        synced_dt = datetime.datetime.now(datetime.timezone.utc)

    changed = False
    for pool in pools:
        if not isinstance(pool, dict):
            continue
        reset_raw = pool.get("reset_at")
        if not reset_raw or not isinstance(reset_raw, str):
            continue
        try:
            reset_dt = datetime.datetime.fromisoformat(reset_raw.replace("Z", "+00:00"))
            if reset_dt.tzinfo is None:
                reset_dt = reset_dt.astimezone()
        except ValueError:
            continue
        if (reset_dt - synced_dt).total_seconds() <= 6 * 3600:
            continue
        name_low = str(pool.get("name") or "").lower()
        brand_key = "claude" if "claude" in name_low else ("gemini" if "gemini" in name_low else None)
        if not brand_key:
            continue
        wl[brand_key] = {
            "percent": pool.get("percent"),
            "reset_at": reset_raw,
            "source": "live",
            "synced_at": synced_raw or now_iso(),
        }
        changed = True
    if changed:
        profile["weekly_limits"] = wl


def apply_live_snapshot(cfg: dict, active_profile: dict, snapshot: dict) -> tuple[dict | None, str | None]:
    """
    Store a freshly read live quota snapshot on the active profile, keyed by
    the account that actually produced it. Returns (stored_snapshot, warning).
    A snapshot from a different account than the profile's bound sign-in is
    cached under its own account instead of being shown on the wrong card.
    """
    snap_email = (snapshot.get("account_email") or "").strip() or None
    sync_active_credential(cfg, fallback_email=snap_email)
    bound_email = (
        (active_profile.get("account_email") or snap_email or "").strip() or None
    )
    if snap_email:
        cache_quota_snapshot(cfg, snap_email, snapshot)
    if not snap_email or not bound_email or snap_email.lower() == bound_email.lower():
        active_profile["live_quota"] = snapshot
        _record_live_weekly_limits(active_profile, snapshot)
        return snapshot, None
    cached = _quota_cache(cfg).get(bound_email.lower())
    active_profile["live_quota"] = cached if isinstance(cached, dict) else None
    return active_profile["live_quota"], (
        f"Canlı oturum ({snap_email}) aktif profilin hesabıyla ({bound_email}) eşleşmiyor."
    )


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def sanitize_profile_id(name: str) -> str:
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    slug = name.translate(tr_map).lower().strip()
    slug = re.sub(r"[^a-z0-9_-]+", "-", slug).strip("-_")
    return slug[:48] or "profil"


# Protects config.json read/write cycles across concurrent HTTP threads.
_CONFIG_LOCK = threading.RLock()


def load_config() -> dict:
    with _CONFIG_LOCK:
        if CONFIG_PATH.exists():
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                cfg = json.load(f)
        else:
            cfg = {
                "antigravity_exe": DEFAULT_ANTIGRAVITY_EXE,
                "extensions_dir": DEFAULT_EXTENSIONS_DIR,
                "profiles_root": DEFAULT_PROFILES_ROOT,
                "active_profile_id": "varsayilan",
                "initial_backup": {
                    "verified": False,
                    "timestamp": None,
                    "path": str(Path(DEFAULT_PROFILES_ROOT) / "_initial_backup"),
                    "file_count": 0,
                    "total_bytes": 0,
                },
                "profiles": [
                    {
                        "id": "varsayilan",
                        "name": "Varsayılan Hesap",
                        "email": "",
                        "note": "Mevcut kurulu Desktop profili",
                        "created_at": now_iso(),
                        "manual_quota_percent": None,
                        "manual_reset_at": None,
                        "last_opened_at": None,
                    }
                ],
            }
            save_config(cfg)

        # Ensure required top-level keys exist
        cfg.setdefault("antigravity_exe", DEFAULT_ANTIGRAVITY_EXE)
        cfg.setdefault("extensions_dir", DEFAULT_EXTENSIONS_DIR)
        cfg.setdefault("profiles_root", DEFAULT_PROFILES_ROOT)
        cfg.setdefault("active_profile_id", "varsayilan")
        cfg.setdefault(
            "initial_backup",
            {
                "verified": False,
                "timestamp": None,
                "path": str(Path(cfg["profiles_root"]) / "_initial_backup"),
                "file_count": 0,
                "total_bytes": 0,
            },
        )
        cfg.setdefault("profiles", [])
        Path(cfg["profiles_root"]).mkdir(parents=True, exist_ok=True)
        return cfg


def save_config(cfg: dict) -> None:
    with _CONFIG_LOCK:
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


def get_profile_paths(cfg: dict, profile_id: str) -> dict:
    """Return paths for a profile (live paths if active, parked paths otherwise)."""
    if cfg.get("active_profile_id") == profile_id:
        return {
            "is_live": True,
            "appdata": LIVE_APPDATA,
            "gemini": LIVE_GEMINI,
            "unified_session": LIVE_UNIFIED_SESSION,
        }
    pdir = Path(cfg["profiles_root"]) / profile_id
    return {
        "is_live": False,
        "appdata": pdir / "appdata",
        "gemini": pdir / "gemini",
        "unified_session": pdir / "antigravity-unified-session",
    }


# ---------------------------------------------------------------------------
# Process & File-Lock Detection (Windows)
# ---------------------------------------------------------------------------

def detect_blocking_processes() -> list[dict]:
    """
    Detect Antigravity.exe and any background processes (language_server, daemon, agy)
    that may hold locks on %APPDATA%\\Antigravity or %USERPROFILE%\\.gemini\\antigravity.

    Uses fast process-name + executable-path inspection (Toolhelp32) instead of
    matching command lines, so unrelated shells/scripts (for example PowerShell
    commands that merely mention an Antigravity path) are never flagged.
    """
    my_pid = os.getpid()
    hits: list[dict] = []
    try:
        for pid, name in _iter_windows_processes():
            if pid == my_pid:
                continue
            low = name.lower()
            match = (
                "antigravity" in low
                or "language_server" in low
                or low == "agy.exe"
                or low.startswith("agy.")
            )
            path = ""
            if not match or "daemon" in low:
                path = _process_image_path(pid)
                low_path = path.lower()
                if not match and (
                    "\\antigravity\\" in low_path
                    or "\\.gemini\\antigravity" in low_path
                    or low_path.endswith("\\antigravity.exe")
                ):
                    match = True
                if not match and "daemon" in low:
                    if any(part in low_path for part in ("antigravity", ".gemini", "agy")):
                        match = True
            if match:
                if not path:
                    path = _process_image_path(pid)
                hits.append({"pid": pid, "name": name, "path": path})
        return hits
    except Exception as e:
        return [{"pid": -1, "name": "process_check_error", "path": str(e)}]


def check_file_locked_win(path: Path) -> bool:
    """
    Non-destructive Windows lock check using CreateFileW with dwShareMode=0.
    Opens read-only without modifying bytes; returns True if another process holds a handle.
    """
    if not path.exists() or not path.is_file():
        return False
    if os.name != "nt":
        return False

    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_SHARING_VIOLATION = 32
    ERROR_LOCK_VIOLATION = 33

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = kernel32.CreateFileW(
        str(path),
        GENERIC_READ,
        0,  # Exclusive share check
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        return err in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION)
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return False


def detect_locked_files() -> list[str]:
    """Check key Antigravity files for active file locks before any swap."""
    candidates = [
        LIVE_APPDATA / "lockfile",
        LIVE_APPDATA / "app_storage.json",
        LIVE_APPDATA / "Preferences",
        LIVE_APPDATA / "Local State",
        LIVE_APPDATA / "logs" / "main.log",
        LIVE_APPDATA / "logs" / "language_server.log",
        LIVE_GEMINI / "conversation_summaries.db",
        LIVE_GEMINI / "conversation_summaries.db-wal",
        LIVE_GEMINI / "antigravity_state.pbtxt",
        LIVE_GEMINI / "agyhub_summaries_proto.pb",
    ]
    locked = []
    for p in candidates:
        if check_file_locked_win(p):
            locked.append(str(p))
    return locked


def _iter_windows_processes() -> list[tuple[int, str]]:
    """Fast, read-only process list via Toolhelp32 (Windows)."""
    if os.name != "nt":
        return []
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    kernel32.Process32FirstW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(PROCESSENTRY32W),
    ]
    kernel32.Process32NextW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(PROCESSENTRY32W),
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []
    result: list[tuple[int, str]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            result.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return result


def detect_antigravity_processes() -> list[dict]:
    """
    Return running Antigravity-related processes (Antigravity.exe, language_server,
    daemon, agy). Uses fast process-name enumeration rather than the broader
    command-line-based blocking-process check.
    """
    hits: list[dict] = []
    for pid, name in _iter_windows_processes():
        low = name.lower()
        if "antigravity" in low or "language_server" in low or low.startswith("agy"):
            hits.append({"pid": pid, "name": name})
        elif "daemon" in low:
            path = _process_image_path(pid).lower()
            if "antigravity" in path or ".gemini" in path or "agy" in path:
                hits.append({"pid": pid, "name": name})
    return hits


def request_graceful_close() -> dict:
    """
    Send a gentle close request to Antigravity.exe (taskkill WITHOUT /F).
    Never force-kills and never touches process memory or files.
    """
    if os.name != "nt":
        return {"sent": False, "detail": "Windows değil"}
    try:
        res = subprocess.run(
            ["taskkill", "/IM", "Antigravity.exe"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return {
            "sent": True,
            "returncode": res.returncode,
            "stdout": (res.stdout or "").strip()[:300],
            "stderr": (res.stderr or "").strip()[:300],
        }
    except Exception as e:
        return {"sent": False, "detail": str(e)[:300]}


def wait_for_graceful_shutdown(
    timeout: float = 15.0, interval: float = 0.5
) -> tuple[bool, str]:
    """
    Poll every `interval` seconds (default 500 ms) for up to `timeout` seconds
    until all Antigravity-related processes are gone AND the existing CreateFileW
    lock check is clean. Read-only: never moves or modifies files.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    last_procs: list[dict] = []
    last_locks: list[str] = []
    while True:
        last_procs = detect_antigravity_processes()
        last_locks = detect_locked_files()
        if not last_procs and not last_locks:
            return True, "temiz"
        if time.monotonic() >= deadline:
            parts = []
            if last_procs:
                names = ", ".join(sorted({p["name"] for p in last_procs}))
                parts.append(f"süreçler: {names}")
            if last_locks:
                parts.append(f"kilitli dosyalar: {', '.join(last_locks[:3])}")
            return False, "; ".join(parts)
        time.sleep(max(0.01, interval))


def check_same_volume(profiles_root: Path) -> tuple[bool, str]:
    """Ensure profiles_root, LIVE_APPDATA, and LIVE_GEMINI are on the same drive (C:)."""
    drives = {
        "profiles_root": os.path.splitdrive(str(profiles_root.resolve()))[0].upper(),
        "live_appdata": os.path.splitdrive(str(LIVE_APPDATA.resolve()))[0].upper(),
        "live_gemini": os.path.splitdrive(str(LIVE_GEMINI.resolve()))[0].upper(),
    }
    unique = set(drives.values())
    if len(unique) != 1:
        return (
            False,
            f"Farklı disk sürücüleri tespit edildi ({drives}). Anlık ve güvenli swap için profil klasörü C: diskinde olmalıdır.",
        )
    return True, next(iter(unique))


# ---------------------------------------------------------------------------
# Safe Initial Backup (Copy + Verification, Never Move)
# ---------------------------------------------------------------------------

def _dir_stats(path: Path) -> tuple[int, int]:
    """Return (file_count, total_bytes) for a directory."""
    if not path.exists():
        return 0, 0
    count = 0
    total = 0
    for root, _, files in os.walk(path):
        for fname in files:
            fp = Path(root) / fname
            try:
                st = fp.lstat()
                count += 1
                total += st.st_size
            except OSError:
                pass
    return count, total


BACKUP_CHUNK_SIZE = 1024 * 1024  # 1 MiB copy chunks for smooth progress updates
PROGRESS_EMIT_INTERVAL = 0.2  # seconds between throttled progress events


class _ProgressReporter:
    """Throttles progress callbacks so streaming never floods the browser.

    Callback errors (for example a disconnected browser) are swallowed so a
    long copy/swap is never aborted just because the UI went away.
    """

    def __init__(self, callback=None, min_interval: float = PROGRESS_EMIT_INTERVAL, clock=None):
        self._callback = callback
        self._min_interval = max(0.0, min_interval)
        self._clock = clock or time.monotonic
        self._last_emit = None

    def emit(self, payload: dict, force: bool = False) -> None:
        if not self._callback:
            return
        now = self._clock()
        if (
            not force
            and self._last_emit is not None
            and (now - self._last_emit) < self._min_interval
        ):
            return
        self._last_emit = now
        try:
            self._callback(dict(payload))
        except Exception:
            pass


def _backup_progress_payload(
    phase: str,
    bytes_done: int = 0,
    bytes_total: int = 0,
    files_done: int = 0,
    files_total: int = 0,
) -> dict:
    if bytes_total > 0:
        percent = min(100.0, max(0.0, round(bytes_done * 100.0 / bytes_total, 1)))
    else:
        percent = 100.0 if phase in ("backup_verify", "backup_finalize") else 0.0
    return {
        "phase": phase,
        "bytes_done": int(bytes_done),
        "bytes_total": int(bytes_total),
        "files_done": int(files_done),
        "files_total": int(files_total),
        "percent": percent,
    }


def _copy_file_with_progress(
    src,
    dst,
    *,
    follow_symlinks: bool = True,
    on_chunk=None,
    on_file_done=None,
) -> None:
    """Copy one file in chunks so the backup can report real byte progress."""
    with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
        while True:
            chunk = fsrc.read(BACKUP_CHUNK_SIZE)
            if not chunk:
                break
            fdst.write(chunk)
            if on_chunk:
                on_chunk(len(chunk))
    shutil.copystat(src, dst, follow_symlinks=follow_symlinks)
    if on_file_done:
        on_file_done()


def perform_safe_initial_backup(cfg: dict, on_progress=None) -> dict:
    """
    Copy current live Antigravity Desktop folders into _initial_backup (NEVER move)
    and verify file counts and byte totals match.

    Optional on_progress receives structured dicts with phase/bytes/files/percent,
    allowing the UI to render a live progress bar during the multi-GB copy.
    """
    reporter = _ProgressReporter(on_progress)

    procs = detect_blocking_processes()
    if procs:
        names = ", ".join(sorted({p["name"] for p in procs}))
        raise RuntimeError(
            f"Güvenli yedekleme için önce Antigravity ve arka plan süreçleri kapatılmalı: {names}"
        )

    locked = detect_locked_files()
    if locked:
        raise RuntimeError(
            f"Kilitli dosyalar tespit edildi, yedekleme iptal edildi: {', '.join(locked[:3])}"
        )

    backup_root = Path(cfg["profiles_root"]) / "_initial_backup"
    tmp_backup = Path(cfg["profiles_root"]) / "_initial_backup_tmp"

    reporter.emit(_backup_progress_payload("backup_scan"), force=True)

    if tmp_backup.exists():
        shutil.rmtree(tmp_backup)
    tmp_backup.mkdir(parents=True, exist_ok=True)

    appdata_stats = _dir_stats(LIVE_APPDATA) if LIVE_APPDATA.exists() else (0, 0)
    gemini_stats = _dir_stats(LIVE_GEMINI) if LIVE_GEMINI.exists() else (0, 0)
    has_session = LIVE_UNIFIED_SESSION.exists() and LIVE_UNIFIED_SESSION.is_file()
    session_bytes = LIVE_UNIFIED_SESSION.stat().st_size if has_session else 0

    src_count = appdata_stats[0] + gemini_stats[0] + (1 if has_session else 0)
    src_bytes = appdata_stats[1] + gemini_stats[1] + session_bytes

    copy_state = {
        "bytes_done": 0,
        "bytes_total": src_bytes,
        "files_done": 0,
        "files_total": src_count,
    }

    def emit_copy(force: bool = False) -> None:
        reporter.emit(
            _backup_progress_payload(
                "backup_copy",
                bytes_done=copy_state["bytes_done"],
                bytes_total=copy_state["bytes_total"],
                files_done=copy_state["files_done"],
                files_total=copy_state["files_total"],
            ),
            force=force,
        )

    def on_chunk(n: int) -> None:
        copy_state["bytes_done"] += n
        emit_copy()

    def on_file_done() -> None:
        copy_state["files_done"] += 1
        emit_copy()

    def copy_fn(src, dst):
        _copy_file_with_progress(
            src, dst, on_chunk=on_chunk, on_file_done=on_file_done
        )

    emit_copy(force=True)
    try:
        if LIVE_APPDATA.exists():
            shutil.copytree(
                LIVE_APPDATA,
                tmp_backup / "appdata",
                symlinks=True,
                copy_function=copy_fn,
            )

        if LIVE_GEMINI.exists():
            shutil.copytree(
                LIVE_GEMINI,
                tmp_backup / "gemini",
                symlinks=True,
                copy_function=copy_fn,
            )

        if has_session:
            copy_fn(LIVE_UNIFIED_SESSION, tmp_backup / "antigravity-unified-session")
    except Exception:
        shutil.rmtree(tmp_backup, ignore_errors=True)
        raise
    emit_copy(force=True)

    # Verify copied stats
    reporter.emit(
        _backup_progress_payload(
            "backup_verify",
            bytes_done=copy_state["bytes_done"],
            bytes_total=copy_state["bytes_total"],
            files_done=copy_state["files_done"],
            files_total=copy_state["files_total"],
        ),
        force=True,
    )
    dst_count = 0
    dst_bytes = 0
    if (tmp_backup / "appdata").exists():
        c, b = _dir_stats(tmp_backup / "appdata")
        dst_count += c
        dst_bytes += b
    if (tmp_backup / "gemini").exists():
        c, b = _dir_stats(tmp_backup / "gemini")
        dst_count += c
        dst_bytes += b
    if (tmp_backup / "antigravity-unified-session").exists():
        dst_count += 1
        dst_bytes += (tmp_backup / "antigravity-unified-session").stat().st_size

    if dst_count != src_count or dst_bytes != src_bytes:
        shutil.rmtree(tmp_backup, ignore_errors=True)
        raise RuntimeError(
            f"Yedek doğrulama başarısız! Kaynak: {src_count} dosya ({src_bytes} B), "
            f"Yedek: {dst_count} dosya ({dst_bytes} B). Hiçbir veri taşınmadı."
        )

    reporter.emit(
        _backup_progress_payload(
            "backup_finalize",
            bytes_done=copy_state["bytes_done"],
            bytes_total=copy_state["bytes_total"],
            files_done=copy_state["files_done"],
            files_total=copy_state["files_total"],
        ),
        force=True,
    )
    meta = {
        "verified": True,
        "timestamp": now_iso(),
        "path": str(backup_root),
        "file_count": dst_count,
        "total_bytes": dst_bytes,
    }
    with (tmp_backup / "backup_meta.json").open("w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    if backup_root.exists():
        shutil.rmtree(backup_root)
    os.replace(tmp_backup, backup_root)

    cfg["initial_backup"] = meta
    save_config(cfg)
    return meta


# ---------------------------------------------------------------------------
# Account-Only Profile Switch (work data is never moved)
# ---------------------------------------------------------------------------

def swap_to_profile(cfg: dict, target_id: str, on_progress=None) -> dict:
    """
    Switch the signed-in Antigravity account WITHOUT moving any work data.

    Conversations, brain, annotations, projects and app data always stay in
    their shared live folders. Only the unified sign-in credential in Windows
    Credential Manager is switched (backed up per account in a DPAPI vault).
    If the target profile has no saved login yet, the current credential is
    removed so Antigravity opens the sign-in screen for the other account.
    """
    reporter = _ProgressReporter(on_progress)
    current_id = cfg.get("active_profile_id")
    if current_id == target_id:
        return {"swapped": False, "message": "Profil zaten aktif."}

    target_profile = _find_profile(cfg, target_id)
    if not target_profile:
        raise RuntimeError(f"Profil bulunamadı: {target_id}")

    # Safety contract: never change sign-in while Antigravity/background
    # processes are running or files are locked.
    procs = detect_blocking_processes()
    if procs:
        summary = ", ".join(f"{p['name']} (PID {p['pid']})" for p in procs[:6])
        raise RuntimeError(
            f"Profil değiştirilemedi: Arka planda çalışan süreçler var. Önce kapatın -> {summary}"
        )
    locked = detect_locked_files()
    if locked:
        raise RuntimeError(
            f"Profil değiştirilemedi: Kilitli dosya(lar) var -> {', '.join(locked[:3])}"
        )

    reporter.emit(
        {
            "phase": "profile_swap",
            "bytes_done": 0,
            "bytes_total": 0,
            "files_done": 0,
            "files_total": 0,
            "percent": 100.0,
        },
        force=True,
    )

    # 1) Save the current live credential under the active profile / vault.
    live = _win_read_credential(UNIFIED_CRED_TARGET)
    previous_blob = (live or {}).get("blob") or b""
    previous_username = (live or {}).get("username") or "antigravity-unified"
    live_email = credential_blob_email(previous_blob) if previous_blob else None
    if previous_blob and live_email:
        try:
            vault_save_credential(cfg, live_email, previous_blob)
        except Exception as e:
            raise RuntimeError(
                f"Mevcut hesap oturumu güvenli kasaya yazılamadı, geçiş iptal edildi: {e}"
            )
        active_profile = _find_profile(cfg, current_id)
        if active_profile is not None:
            bound_email = (active_profile.get("account_email") or "").strip() or None
            if not bound_email:
                active_profile["account_email"] = live_email
            lq = active_profile.get("live_quota")
            if isinstance(lq, dict):
                cache_quota_snapshot(
                    cfg, lq.get("account_email") or bound_email or live_email, lq
                )

    # 2) Resolve the target profile's saved login.
    original_target_email = target_profile.get("account_email")
    original_target_quota = target_profile.get("live_quota")
    target_email = (target_profile.get("account_email") or "").strip() or None
    target_blob = vault_load_credential(cfg, target_email) if target_email else None
    needs_sign_in = False
    restored = False
    cred_changed = False

    try:
        if target_blob:
            _win_write_credential(UNIFIED_CRED_TARGET, target_blob, previous_username)
            cred_changed = True
            restored = True
        else:
            # No saved login for this profile: clear the live credential so the
            # app asks for sign-in instead of silently using the other account.
            deleted = _win_delete_credential(UNIFIED_CRED_TARGET)
            cred_changed = deleted
            needs_sign_in = True
            target_email = None
            target_profile["account_email"] = None
        if target_email:
            cached = _quota_cache(cfg).get(target_email.lower())
            target_profile["live_quota"] = cached if isinstance(cached, dict) else None
        else:
            target_profile["live_quota"] = None
        cfg["active_profile_id"] = target_id
        save_config(cfg)
    except Exception as e:
        # Roll back the credential manager entry so the current account keeps working.
        try:
            if cred_changed:
                if previous_blob:
                    _win_write_credential(UNIFIED_CRED_TARGET, previous_blob, previous_username)
                else:
                    _win_delete_credential(UNIFIED_CRED_TARGET)
        except Exception:
            pass
        cfg["active_profile_id"] = current_id
        target_profile["account_email"] = original_target_email
        target_profile["live_quota"] = original_target_quota
        raise RuntimeError(
            f"Hesap oturumu değiştirilirken hata oluştu, tüm değişiklikler geri alındı: {e}"
        )

    if restored:
        msg = (
            f"'{target_profile['name']}' profiline geçildi; kayıtlı hesap oturumu geri yüklendi. "
            "Çalışmalar taşınmadı, yerinde kaldı."
        )
    else:
        msg = (
            f"'{target_profile['name']}' profiline geçildi. Bu profilde kayıtlı oturum yok; "
            "Antigravity giriş ekranıyla açıldı. Diğer Google hesabıyla giriş yapıp "
            "panelde Yenile'ye basın. Çalışmalar taşınmadı, yerinde kaldı."
        )
    return {
        "swapped": True,
        "previous_profile_id": current_id,
        "active_profile_id": target_id,
        "previous_account_email": live_email,
        "account_email": target_email,
        "needs_sign_in": needs_sign_in,
        "login_restored": restored,
        "data_moved": False,
        "message": msg,
    }


def launch_antigravity(cfg: dict) -> dict:
    exe = Path(cfg.get("antigravity_exe") or DEFAULT_ANTIGRAVITY_EXE)
    if not exe.exists():
        raise RuntimeError(f"Antigravity çalıştırılabilir dosyası bulunamadı: {exe}")

    args = [str(exe)]
    ext_dir = cfg.get("extensions_dir")
    if ext_dir and Path(ext_dir).exists():
        args.extend(["--extensions-dir", ext_dir])

    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    subprocess.Popen(
        args,
        cwd=str(exe.parent),
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )
    return {"launched": True, "exe": str(exe)}


# ---------------------------------------------------------------------------
# Read-Only Metadata & Quota Inspection (Manual Refresh Only)
# ---------------------------------------------------------------------------

def _read_tail(path: Path, max_bytes: int = 262144) -> str:
    if not path.exists() or not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            return f.read().decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _pid_is_alive(pid: int) -> bool:
    """Check a Windows PID without touching the target process."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _process_image_path(pid: int) -> str:
    """Return the executable path for a PID (Windows, read-only)."""
    if os.name != "nt" or pid <= 0:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint32(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def find_live_daemon() -> dict | None:
    """
    Find the newest daemon registration whose PID is still a live
    language_server/antigravity process. Returns the JSON object in memory only.
    """
    if not LIVE_DAEMON_DIR.exists():
        return None

    candidates: list[tuple[float, dict]] = []
    for path in LIVE_DAEMON_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            pid = int(data.get("pid") or 0)
            token = str(data.get("csrfToken") or "")
            https_port = int(data.get("httpsPort") or 0)
            http_port = int(data.get("httpPort") or 0)
            if pid <= 0 or not token or not (https_port or http_port):
                continue
            if not _pid_is_alive(pid):
                continue
            exe_name = Path(_process_image_path(pid)).name.lower()
            if not any(part in exe_name for part in ("language_server", "antigravity", "agy")):
                continue
            candidates.append((path.stat().st_mtime, data))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _local_json_request(
    port: int, scheme: str, path: str, csrf_token: str, payload: dict
) -> dict:
    """POST a JSON request to 127.0.0.1 only. Never logs the CSRF token."""
    # urllib.request yalnızca canlı kota okurken yüklenir (boşta RAM tasarrufu).
    import urllib.request

    url = f"{scheme}://127.0.0.1:{int(port)}{path}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "X-Codeium-Csrf-Token": csrf_token,
        },
    )
    context = None
    if scheme == "https":
        # Local language_server uses a self-signed certificate.
        # ssl yalnızca canlı kota okunurken yüklenir (boşta RAM tasarrufu).
        import ssl

        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, context=context, timeout=6) as response:
        raw = response.read()
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("unexpected response type")
    return data


def _fraction_to_percent(value) -> float | None:
    if value is None:
        return None
    try:
        fraction = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(100.0, round(fraction * 100.0, 2)))


def _local_json_request_any_port(daemon: dict, path: str, payload: dict) -> dict | None:
    """Try the daemon's HTTPS port first, then HTTP. Returns None on failure."""
    token = str(daemon.get("csrfToken") or "")
    https_port = int(daemon.get("httpsPort") or 0)
    http_port = int(daemon.get("httpPort") or 0)
    for port, scheme in ((https_port, "https"), (http_port, "http")):
        if not port:
            continue
        try:
            return _local_json_request(port, scheme, path, token, payload)
        except Exception:
            continue
    return None


def _quota_summary_brand(group: dict) -> str | None:
    name = str(group.get("displayName") or group.get("name") or "").lower()
    if "claude" in name or "gpt" in name:
        return "claude"
    if "gemini" in name:
        return "gemini"
    return None


def _parse_quota_summary(response: dict) -> dict:
    """
    Parse RetrieveUserQuotaSummary into per-brand weekly limit entries.
    Returns {} when the response has no usable weekly bucket.
    """
    if not isinstance(response, dict):
        return {}
    summary = response.get("response")
    if not isinstance(summary, dict):
        summary = response
    groups = summary.get("groups")
    if not isinstance(groups, list):
        return {}

    weekly: dict[str, dict] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        brand = _quota_summary_brand(group)
        if not brand:
            continue
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            window = str(bucket.get("window") or "").strip().lower()
            bucket_id = str(bucket.get("bucketId") or "").strip().lower()
            if window != "weekly" and "weekly" not in bucket_id:
                continue
            reset_at = bucket.get("resetTime") or None
            percent = _fraction_to_percent(bucket.get("remainingFraction"))
            if percent is None:
                if not reset_at:
                    continue
                # Proto3 JSON omits a zero fraction: an existing reset means 0%.
                percent = 0.0
            weekly[brand] = {
                "percent": percent,
                "reset_at": reset_at,
                "source": "live",
            }
            break
    return weekly


def fetch_live_quota() -> dict:
    """
    Read the live quota from the local Antigravity language_server (127.0.0.1 only).
    This is invoked only when the user presses "Yenile". No polling, no wakeup,
    no outbound requests. The CSRF token is kept in memory and never persisted.
    """
    daemon = find_live_daemon()
    if not daemon:
        raise RuntimeError(
            "Canlı kota okunamadı: çalışan Antigravity language_server daemon kaydı bulunamadı."
        )

    token = str(daemon.get("csrfToken") or "")
    https_port = int(daemon.get("httpsPort") or 0)
    http_port = int(daemon.get("httpPort") or 0)
    response = None
    attempts: list[str] = []

    if https_port:
        try:
            response = _local_json_request(
                https_port, "https", LANGUAGE_SERVER_GET_USER_STATUS, token, {}
            )
        except Exception as exc:
            attempts.append(f"https:{https_port} ({type(exc).__name__})")

    if response is None and http_port:
        try:
            response = _local_json_request(
                http_port, "http", LANGUAGE_SERVER_GET_USER_STATUS, token, {}
            )
        except Exception as exc:
            attempts.append(f"http:{http_port} ({type(exc).__name__})")

    if response is None:
        detail = ", ".join(attempts) if attempts else "port yok"
        raise RuntimeError(
            f"Canlı kota okunamadı: yerel language_server servisine bağlanılamadı ({detail})."
        )

    user_status = response.get("userStatus")
    if not isinstance(user_status, dict):
        raise RuntimeError("Canlı kota okunamadı: yerel yanıtta userStatus bulunamadı.")

    model_cfg = user_status.get("cascadeModelConfigData")
    if not isinstance(model_cfg, dict) or not model_cfg.get("clientModelConfigs"):
        model_cfg = user_status.get("remoteCascadeModelConfigOverride")
    raw_models = model_cfg.get("clientModelConfigs") if isinstance(model_cfg, dict) else []
    if not isinstance(raw_models, list):
        raw_models = []

    models: list[dict] = []
    seen_models: set[tuple[str, float, str]] = set()
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        quota = item.get("quotaInfo")
        if not isinstance(quota, dict):
            continue
        reset_at = quota.get("resetTime") or None
        fraction = quota.get("remainingFraction")
        if fraction is None:
            # Proto3 JSON omits a zero/default fraction. If a reset exists,
            # the pool is exhausted and must be treated as 0%.
            if not reset_at:
                continue
            percent = 0.0
        else:
            parsed = _fraction_to_percent(fraction)
            if parsed is None:
                if not reset_at:
                    continue
                percent = 0.0
            else:
                percent = parsed

        label = str(item.get("label") or item.get("modelId") or "Model").strip()
        display = re.sub(
            r"\s*\((Low|Medium|High|XHigh)\)\s*$", "", label, flags=re.IGNORECASE
        ).strip() or label
        model_id = str(item.get("modelId") or "").strip()
        brand = (
            "Claude"
            if model_id.lower().startswith("claude") or display.lower().startswith("claude")
            else "Gemini"
        )
        key = (display, percent, reset_at or "")
        if key in seen_models:
            continue
        seen_models.add(key)
        models.append(
            {
                "name": display,
                "model_id": model_id,
                "brand": brand,
                "percent": percent,
                "reset_at": reset_at,
            }
        )

    if not models:
        raise RuntimeError(
            "Canlı kota okunamadı: yerel yanıtta model/kota (remainingFraction) bilgisi bulunamadı."
        )

    pools_by_key: dict[tuple[float, str], dict] = {}
    for model in models:
        key = (model["percent"], model["reset_at"] or "")
        pool = pools_by_key.setdefault(
            key,
            {
                "percent": model["percent"],
                "reset_at": model["reset_at"],
                "brands": set(),
                "models": [],
            },
        )
        pool["brands"].add(model["brand"])
        pool["models"].append(model["name"])

    pools: list[dict] = []
    for pool in pools_by_key.values():
        brands = sorted(pool["brands"])
        pools.append(
            {
                "name": (" / ".join(brands) + " Havuzu") if brands else "Kota Havuzu",
                "percent": pool["percent"],
                "reset_at": pool["reset_at"],
                "models": pool["models"],
            }
        )
    pools.sort(key=lambda p: (p["percent"], p["reset_at"] or ""))
    general = pools[0]

    weekly_limits = None
    try:
        summary_response = _local_json_request_any_port(
            daemon, LANGUAGE_SERVER_QUOTA_SUMMARY, {}
        )
        if summary_response:
            weekly_limits = _parse_quota_summary(summary_response) or None
    except Exception:
        weekly_limits = None

    plan_status = user_status.get("planStatus")
    plan_info = plan_status.get("planInfo") if isinstance(plan_status, dict) else {}
    if not isinstance(plan_info, dict):
        plan_info = {}
    user_tier = user_status.get("userTier")
    tier_name = (
        str(user_tier.get("name") or "").strip()
        if isinstance(user_tier, dict)
        else ""
    )

    return {
        "source": "language_server",
        "percent": general["percent"],
        "reset_at": general.get("reset_at"),
        "last_synced_at": now_iso(),
        "plan": str(plan_info.get("planName") or "").strip() or None,
        "tier": tier_name or None,
        "weekly_limits": weekly_limits,
        "account_email": str(user_status.get("email") or "").strip() or None,
        "pools": [
            {
                "name": pool["name"],
                "percent": pool["percent"],
                "reset_at": pool["reset_at"],
            }
            for pool in pools
        ],
        "models": [
            {
                "name": model["name"],
                "percent": model["percent"],
                "reset_at": model["reset_at"],
            }
            for model in models
        ],
    }


def graceful_switch_to_profile(
    cfg: dict,
    target_id: str,
    on_event=None,
    timeout: float = 15.0,
    interval: float = 0.5,
) -> dict:
    """
    One-click safe account switch:
      1) snapshot the active profile's live quota (if Antigravity is running;
         snapshot failure is a non-fatal warning),
      2) gently close Antigravity (taskkill without /F),
      3) wait up to `timeout` for all Antigravity processes and file locks to clear,
      4) swap only the unified sign-in credential (work data is never moved),
      5) launch Antigravity.

    On close/lock timeout no credential/files are touched and swap is never called.
    """
    def emit(event: dict) -> None:
        if on_event:
            try:
                on_event(event)
            except Exception:
                pass

    target_profile = next(
        (p for p in cfg.get("profiles", []) if p.get("id") == target_id), None
    )
    if not target_profile:
        raise RuntimeError(f"Profil bulunamadı: {target_id}")
    active_id = cfg.get("active_profile_id")
    if active_id == target_id:
        raise RuntimeError("Hedef profil zaten aktif.")
    active_profile = next(
        (p for p in cfg.get("profiles", []) if p.get("id") == active_id), None
    )

    warning = None
    emit({"type": "step", "step": "snapshot", "status": "start"})
    running = detect_antigravity_processes()
    if running:
        try:
            snapshot = fetch_live_quota()
            if not active_profile:
                raise RuntimeError("Aktif profil kaydı bulunamadı.")
            _stored, mismatch = apply_live_snapshot(cfg, active_profile, snapshot)
            save_config(cfg)
            if mismatch:
                warning = mismatch
                emit({"type": "warning", "message": mismatch})
        except Exception as e:
            warning = f"Snapshot alınamadı: {e}"
            emit({"type": "warning", "message": warning + " İşleme devam ediliyor."})
        emit({"type": "step", "step": "snapshot", "status": "done"})

        emit({"type": "step", "step": "close", "status": "start"})
        request_graceful_close()
        wait_ok, _wait_detail = wait_for_graceful_shutdown(
            timeout=timeout, interval=interval
        )
        if not wait_ok:
            raise RuntimeError(
                "Antigravity 15 sn içinde kapanmadı, açık işlemi kontrol edip manuel kapatın."
            )
        emit({"type": "step", "step": "close", "status": "done"})
    else:
        # Nothing to snapshot/close; the UI shows the close step as skipped.
        emit({"type": "step", "step": "snapshot", "status": "done"})
        emit({"type": "step", "step": "close", "status": "skipped"})

    emit({"type": "step", "step": "swap", "status": "start"})

    def on_swap_progress(payload: dict) -> None:
        emit({"type": "progress", **payload})

    swap_info = swap_to_profile(cfg, target_id, on_progress=on_swap_progress)
    emit({"type": "step", "step": "swap", "status": "done"})

    emit({"type": "step", "step": "launch", "status": "start"})
    launch_info = launch_antigravity(cfg)
    target_profile["last_opened_at"] = now_iso()
    save_config(cfg)
    emit({"type": "step", "step": "launch", "status": "done"})

    return {
        "ok": True,
        "swap": swap_info,
        "launch": launch_info,
        "snapshot_warning": warning,
        "state": build_state_payload(cfg),
    }


def inspect_profile_readonly(
    cfg: dict, profile: dict, live_account: dict | None = None
) -> dict:
    """
    Pure read-only inspection of a profile's local files.
    Never makes network requests, never writes to profile folders, never exposes tokens.
    """
    if live_account is None:
        live_account = get_live_unified_account()
    live_present = bool(live_account.get("present"))
    live_email = live_account.get("email") or None

    paths = get_profile_paths(cfg, profile["id"])
    appdata: Path = paths["appdata"]
    gemini: Path = paths["gemini"]

    scope_id = None
    scope_file = appdata / "credential-user-scope"
    if scope_file.exists():
        try:
            scope_id = scope_file.read_text(encoding="utf-8", errors="ignore").strip()[:32]
        except OSError:
            pass

    plan_tier = None
    last_log_time = None
    ls_log = appdata / "logs" / "language_server.log"
    if ls_log.exists():
        text = _read_tail(ls_log)
        tier_matches = re.findall(r'Unified sign-in chose "([^"]+)"', text)
        if tier_matches:
            plan_tier = tier_matches[-1]
        try:
            mtime = ls_log.stat().st_mtime
            last_log_time = datetime.datetime.fromtimestamp(mtime).astimezone().isoformat(
                timespec="seconds"
            )
        except OSError:
            pass

    # Fallback read-only check for legacy/hybrid IDE state.vscdb (email & name only, NO apiKey)
    detected_email = None
    detected_name = None
    vscdb = appdata / "User" / "globalStorage" / "state.vscdb"
    if vscdb.exists():
        try:
            # sqlite3 yalnızca gerektiğinde yüklenir (boşta RAM tasarrufu).
            import sqlite3

            conn = sqlite3.connect(f"file:{vscdb}?mode=ro", uri=True, timeout=1.0)
            row = conn.execute(
                "SELECT value FROM ItemTable WHERE key = 'antigravityAuthStatus'"
            ).fetchone()
            conn.close()
            if row and row[0]:
                obj = json.loads(row[0])
                if isinstance(obj, dict):
                    detected_email = obj.get("email") or None
                    detected_name = obj.get("name") or None
        except Exception:
            pass

    has_data = appdata.exists() and any(appdata.iterdir()) if appdata.exists() else False
    is_active = cfg.get("active_profile_id") == profile["id"]
    saved_email = (profile.get("account_email") or "").strip() or None
    has_saved_login = bool(saved_email and vault_has_credential(cfg, saved_email))

    if is_active:
        account_email = live_email
        is_signed_in_hint = live_present
    else:
        account_email = saved_email
        is_signed_in_hint = has_saved_login
    needs_sign_in = bool(is_active and not live_present)

    live_quota = profile.get("live_quota")
    if not isinstance(live_quota, dict):
        live_quota = None
    if is_active and not live_present:
        # Signed out: do not present an old snapshot as the current quota.
        live_quota = None
    has_live_quota = bool(live_quota and live_quota.get("percent") is not None)
    quota_account = live_quota.get("account_email") if live_quota else None
    quota_account_mismatch = bool(
        quota_account
        and account_email
        and str(quota_account).strip().lower() != str(account_email).strip().lower()
    )

    if has_live_quota:
        plan_label = live_quota.get("plan") or live_quota.get("tier")
        auto_quota_status = "Canlı kota" + (f" · {plan_label}" if plan_label else "")
        quota_mode = "live"
    else:
        quota_mode = "manual"
        if is_active and not live_present:
            auto_quota_status = "Antigravity oturumu bekleniyor — giriş yapıp Yenile'ye basın"
        elif is_active:
            auto_quota_status = "Canlı kota snapshot'ı yok — Yenile ile okuyun"
        elif not has_saved_login:
            auto_quota_status = "Kayıtlı hesap yok — Geç & Aç ile diğer hesapla giriş yapın"
        else:
            auto_quota_status = "Pasif profil — son canlı snapshot kullanılır"

    return {
        **profile,
        "is_active": is_active,
        "account_email": account_email,
        "saved_account_email": saved_email,
        "has_saved_login": has_saved_login,
        "needs_sign_in": needs_sign_in,
        "quota_account_mismatch": quota_account_mismatch,
        "has_data": has_data,
        "signed_in_hint": is_signed_in_hint,
        "credential_scope": scope_id,
        "plan_tier": plan_tier,
        "detected_email": detected_email,
        "detected_name": detected_name,
        "last_activity_at": last_log_time,
        "quota_mode": quota_mode,
        "quota_status_text": auto_quota_status,
        "live_quota": live_quota,
        "paths": {
            "appdata": str(appdata),
            "gemini": str(gemini),
        },
    }


def build_state_payload(cfg: dict, include_process_check: bool = True) -> dict:
    live_account = get_live_unified_account()
    profiles = [
        inspect_profile_readonly(cfg, p, live_account) for p in cfg.get("profiles", [])
    ]
    procs = detect_blocking_processes() if include_process_check else []
    ok_vol, vol_info = check_same_volume(Path(cfg["profiles_root"]))
    return {
        "refreshed_at": now_iso(),
        "active_profile_id": cfg.get("active_profile_id"),
        "unified_sign_in": live_account,
        "settings": {
            "antigravity_exe": cfg.get("antigravity_exe"),
            "extensions_dir": cfg.get("extensions_dir"),
            "profiles_root": cfg.get("profiles_root"),
            "same_volume_ok": ok_vol,
            "volume_info": vol_info,
            "autostart_enabled": tray.autostart_enabled_safe(),
            "tray_supported": tray.IS_WINDOWS,
        },
        "initial_backup": cfg.get("initial_backup"),
        "blocking_processes": procs,
        "is_antigravity_running": len(procs) > 0,
        "profiles": profiles,
    }


# ---------------------------------------------------------------------------
# HTTP API Server (127.0.0.1 only)
# ---------------------------------------------------------------------------

# Prevents concurrent switch requests (double-click / multiple tabs).
_SWITCH_LOCK = threading.Lock()
MAX_JSON_BODY_BYTES = 1024 * 1024  # 1 MiB safety cap for local API JSON payloads
_ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _BadRequestError(ValueError):
    """Raised when an HTTP request body or header is malformed (400/413)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _is_allowed_local_host(host_header: str | None, server_port: int) -> bool:
    """Validate Host header to block DNS rebinding attacks."""
    if not host_header:
        return True
    raw = host_header.strip()
    try:
        parsed = urllib.parse.urlsplit(f"http://{raw}")
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in _ALLOWED_LOCAL_HOSTS:
        return False
    if parsed.port is not None and parsed.port != server_port:
        return False
    return True


def _is_allowed_local_origin(origin_or_referer: str | None, server_port: int) -> bool:
    """Validate Origin / Referer header against this local server only."""
    if not origin_or_referer:
        return True
    try:
        parsed = urllib.parse.urlsplit(origin_or_referer.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "http":
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in _ALLOWED_LOCAL_HOSTS:
        return False
    port = parsed.port if parsed.port is not None else 80
    return port == server_port


class PanelHandler(BaseHTTPRequestHandler):
    server_version = "AntigravityPanel/1.0"

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        finally:
            # İstek sonrası boşta kalan sayfaları working set'ten çıkar.
            tray.trim_working_set()

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _validate_host_header(self) -> bool:
        port = getattr(self.server, "server_port", PORT)
        if not _is_allowed_local_host(self.headers.get("Host"), port):
            self._send_json({"error": "Geçersiz Host başlığı reddedildi."}, 403)
            return False
        return True

    def _validate_post_security(self) -> bool:
        if not self._validate_host_header():
            return False
        port = getattr(self.server, "server_port", PORT)
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site == "cross-site":
            self._send_json({"error": "Cross-site istek reddedildi."}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin is not None and not _is_allowed_local_origin(origin, port):
            self._send_json({"error": "Yetkisiz Origin başlığı reddedildi."}, 403)
            return False
        referer = self.headers.get("Referer")
        if origin is None and referer is not None and not _is_allowed_local_origin(referer, port):
            self._send_json({"error": "Yetkisiz Referer başlığı reddedildi."}, 403)
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send_json(
                {"error": "POST istekleri application/json Content-Type gerektirir."},
                415,
            )
            return False
        return True

    def log_message(self, format: str, *args) -> None:
        # pythonw.exe altında stdout boş olabilir; sessizce yut.
        if sys.stdout is None:
            return
        try:
            sys.stdout.write(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {format % args}\n")
            sys.stdout.flush()
        except Exception:
            pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise _BadRequestError("Geçersiz Content-Length başlığı.", 400) from exc
        if length < 0:
            raise _BadRequestError("Geçersiz Content-Length başlığı.", 400)
        if length > MAX_JSON_BODY_BYTES:
            raise _BadRequestError("İstek gövdesi izin verilen boyutu aşıyor.", 413)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _BadRequestError("Geçersiz JSON gövdesi.", 400) from exc
        if not isinstance(parsed, dict):
            raise _BadRequestError("JSON gövdesi nesne (object) olmalıdır.", 400)
        return parsed

    def _start_ndjson(self) -> None:
        # HTTP/1.1 chunked stream so the UI receives real step-by-step progress.
        self.protocol_version = "HTTP/1.1"
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self._send_security_headers()
        self.end_headers()
        self.close_connection = True

    def _write_ndjson(self, payload: dict) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.wfile.write(f"{len(data):X}\r\n".encode("ascii"))
        self.wfile.write(data)
        self.wfile.write(b"\r\n")
        self.wfile.flush()

    def _end_ndjson(self) -> None:
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def _handle_switch(self, cfg: dict, target_id: str) -> None:
        self._start_ndjson()
        warning = None
        try:
            def on_event(event: dict) -> None:
                nonlocal warning
                if event.get("type") == "warning":
                    warning = event.get("message")
                self._write_ndjson(event)

            result = graceful_switch_to_profile(cfg, target_id, on_event=on_event)
            self._write_ndjson({"type": "done", **result})
        except Exception as e:
            try:
                self._write_ndjson(
                    {
                        "type": "error",
                        "ok": False,
                        "error": str(e),
                        "warning": warning,
                    }
                )
            except Exception:
                pass
        finally:
            try:
                self._end_ndjson()
            except Exception:
                pass

    def _handle_backup_stream(self, cfg: dict) -> None:
        self._start_ndjson()
        try:
            def on_progress(payload: dict) -> None:
                self._write_ndjson({"type": "progress", **payload})

            meta = perform_safe_initial_backup(cfg, on_progress=on_progress)
            self._write_ndjson(
                {
                    "type": "done",
                    "ok": True,
                    "initial_backup": meta,
                    "state": build_state_payload(cfg),
                }
            )
        except Exception as e:
            try:
                self._write_ndjson({"type": "error", "ok": False, "error": str(e)})
            except Exception:
                pass
        finally:
            try:
                self._end_ndjson()
            except Exception:
                pass

    def do_GET(self) -> None:
        if not self._validate_host_header():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/state":
            cfg = load_config()
            try:
                sync_active_credential(cfg)
            except Exception:
                pass
            self._send_json(build_state_payload(cfg, include_process_check=True))
            return

        # Serve static files from public/
        public_root = PUBLIC_DIR.resolve()
        if path == "/" or path == "":
            file_path = (public_root / "index.html").resolve()
        else:
            rel = path.lstrip("/")
            file_path = (public_root / rel).resolve()
            if not file_path.is_relative_to(public_root):
                self.send_error(HTTPStatus.FORBIDDEN)
                return

        if file_path.exists() and file_path.is_file():
            # mimetypes yalnızca statik dosya sunulurken yüklenir.
            import mimetypes

            ctype, _ = mimetypes.guess_type(str(file_path))
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self._validate_post_security():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
            cfg = load_config()

            if path == "/api/refresh":
                # Live quota is read ONLY on this explicit user action.
                try:
                    sync_active_credential(cfg)
                except Exception:
                    pass
                state = build_state_payload(cfg, include_process_check=True)
                live_quota = None
                live_error = None
                active_id = cfg.get("active_profile_id")
                active_profile = next(
                    (p for p in cfg.get("profiles", []) if p.get("id") == active_id), None
                )
                if active_profile:
                    try:
                        snapshot = fetch_live_quota()
                        live_quota, mismatch = apply_live_snapshot(
                            cfg, active_profile, snapshot
                        )
                        if mismatch:
                            live_error = mismatch
                        save_config(cfg)
                        fresh_state = build_state_payload(cfg, include_process_check=False)
                        # Preserve the process check result from the first pass.
                        fresh_state["blocking_processes"] = state.get("blocking_processes", [])
                        fresh_state["is_antigravity_running"] = state.get(
                            "is_antigravity_running", False
                        )
                        state = fresh_state
                    except Exception as e:
                        live_error = str(e)
                        live_quota = None
                state["live_quota"] = live_quota
                state["live_quota_error"] = live_error
                self._send_json(state)
                return

            # /api/profiles/<id>/switch  (NDJSON step stream: snapshot -> close -> swap -> launch)
            m_switch = re.match(r"^/api/profiles/([^/]+)/switch$", path)
            if m_switch:
                pid = urllib.parse.unquote(m_switch.group(1))
                profile = next((p for p in cfg["profiles"] if p["id"] == pid), None)
                if not profile:
                    self._send_json({"error": "Profil bulunamadı."}, 404)
                    return
                if cfg.get("active_profile_id") == pid:
                    self._send_json({"error": "Hedef profil zaten aktif."}, 409)
                    return
                if not _SWITCH_LOCK.acquire(blocking=False):
                    self._send_json({"error": "Profil geçişi zaten devam ediyor."}, 409)
                    return
                try:
                    self._handle_switch(cfg, pid)
                finally:
                    _SWITCH_LOCK.release()
                return

            if path == "/api/backup":
                wants_stream = bool(body.get("stream")) or (
                    "application/x-ndjson" in str(self.headers.get("Accept", "")).lower()
                )
                if not _SWITCH_LOCK.acquire(blocking=False):
                    self._send_json(
                        {"error": "Başka bir profil işlemi zaten devam ediyor."}, 409
                    )
                    return
                try:
                    if wants_stream:
                        self._handle_backup_stream(cfg)
                        return
                    meta = perform_safe_initial_backup(cfg)
                    self._send_json(
                        {
                            "ok": True,
                            "initial_backup": meta,
                            "state": build_state_payload(cfg),
                        }
                    )
                finally:
                    _SWITCH_LOCK.release()
                return

            if path == "/api/profiles":
                name = (body.get("name") or "").strip()
                if not name:
                    self._send_json({"error": "Profil adı boş olamaz."}, 400)
                    return
                base_id = sanitize_profile_id(name)
                existing_ids = {p["id"] for p in cfg["profiles"]}
                pid = base_id
                i = 2
                while pid in existing_ids or pid in ("_initial_backup", "_initial_backup_tmp"):
                    pid = f"{base_id}-{i}"
                    i += 1

                # Profiles hold only account sign-in metadata; work data stays shared.
                new_profile = {
                    "id": pid,
                    "name": name,
                    "email": (body.get("email") or "").strip(),
                    "note": (body.get("note") or "").strip(),
                    "created_at": now_iso(),
                    "manual_quota_percent": 100,
                    "manual_reset_at": None,
                    "last_opened_at": None,
                }
                cfg["profiles"].append(new_profile)
                save_config(cfg)
                self._send_json({"ok": True, "profile": new_profile, "state": build_state_payload(cfg)}, 201)
                return

            if path == "/api/settings":
                if "autostart" in body:
                    try:
                        ok_auto = tray.set_autostart_enabled(bool(body["autostart"]))
                    except OSError as e:
                        self._send_json(
                            {"error": f"Otomatik başlatma ayarı kaydedilemedi: {e}"}, 500
                        )
                        return
                    if not ok_auto:
                        self._send_json(
                            {"error": "Otomatik başlatma yalnızca Windows'ta kullanılabilir."},
                            400,
                        )
                        return
                if "antigravity_exe" in body:
                    cfg["antigravity_exe"] = str(body["antigravity_exe"]).strip()
                if "extensions_dir" in body:
                    cfg["extensions_dir"] = str(body["extensions_dir"]).strip()
                if "profiles_root" in body:
                    new_root = str(body["profiles_root"]).strip()
                    if new_root:
                        ok_vol, vol_msg = check_same_volume(Path(new_root))
                        if not ok_vol:
                            self._send_json({"error": vol_msg}, 400)
                            return
                        Path(new_root).mkdir(parents=True, exist_ok=True)
                        cfg["profiles_root"] = new_root
                save_config(cfg)
                self._send_json({"ok": True, "state": build_state_payload(cfg)})
                return

            # /api/profiles/<id>/open
            m_open = re.match(r"^/api/profiles/([^/]+)/open$", path)
            if m_open:
                pid = urllib.parse.unquote(m_open.group(1))
                profile = next((p for p in cfg["profiles"] if p["id"] == pid), None)
                if not profile:
                    self._send_json({"error": "Profil bulunamadı."}, 404)
                    return

                needs_swap = cfg.get("active_profile_id") != pid
                if needs_swap and not _SWITCH_LOCK.acquire(blocking=False):
                    self._send_json({"error": "Profil geçişi zaten devam ediyor."}, 409)
                    return
                try:
                    swap_info = {"swapped": False, "message": "Aktif profil doğrudan başlatıldı."}
                    if needs_swap:
                        swap_info = swap_to_profile(cfg, pid)

                    launch_info = launch_antigravity(cfg)
                    profile["last_opened_at"] = now_iso()
                    save_config(cfg)
                    self._send_json(
                        {
                            "ok": True,
                            "swap": swap_info,
                            "launch": launch_info,
                            "state": build_state_payload(cfg),
                        }
                    )
                finally:
                    if needs_swap:
                        _SWITCH_LOCK.release()
                return

            # /api/profiles/<id>/update
            m_upd = re.match(r"^/api/profiles/([^/]+)/update$", path)
            if m_upd:
                pid = urllib.parse.unquote(m_upd.group(1))
                profile = next((p for p in cfg["profiles"] if p["id"] == pid), None)
                if not profile:
                    self._send_json({"error": "Profil bulunamadı."}, 404)
                    return

                if "name" in body and str(body["name"]).strip():
                    profile["name"] = str(body["name"]).strip()
                if "email" in body:
                    profile["email"] = str(body["email"]).strip()
                if "note" in body:
                    profile["note"] = str(body["note"]).strip()
                if "manual_quota_percent" in body:
                    val = body["manual_quota_percent"]
                    if val is None or val == "":
                        profile["manual_quota_percent"] = None
                    else:
                        profile["manual_quota_percent"] = max(0, min(100, int(val)))
                if "manual_reset_at" in body:
                    val = body["manual_reset_at"]
                    profile["manual_reset_at"] = str(val).strip() if val else None
                if "manual_weekly_reset_at" in body:
                    val = body["manual_weekly_reset_at"]
                    profile["manual_weekly_reset_at"] = str(val).strip() if val else None
                if "weekly_limits" in body and isinstance(body["weekly_limits"], dict):
                    wl = profile.get("weekly_limits")
                    if not isinstance(wl, dict):
                        wl = {}
                    for brand_key in ("gemini", "claude"):
                        if brand_key not in body["weekly_limits"]:
                            continue
                        entry = body["weekly_limits"][brand_key]
                        if entry is None:
                            wl.pop(brand_key, None)
                        elif isinstance(entry, dict):
                            pct_raw = entry.get("percent")
                            pct_val = (
                                None
                                if pct_raw is None or pct_raw == ""
                                else max(0.0, min(100.0, float(pct_raw)))
                            )
                            rst_raw = entry.get("reset_at")
                            rst_val = str(rst_raw).strip() if rst_raw else None
                            if pct_val is None and not rst_val:
                                wl.pop(brand_key, None)
                            else:
                                wl[brand_key] = {
                                    "percent": pct_val,
                                    "reset_at": rst_val,
                                    "source": "manual",
                                    "synced_at": now_iso(),
                                }
                    profile["weekly_limits"] = wl

                if "manual_quota_percent" in body or "manual_reset_at" in body:
                    # Manual values override the live snapshot as a fallback;
                    # the next explicit "Yenile" press restores live data.
                    profile["live_quota"] = None

                save_config(cfg)
                self._send_json({"ok": True, "profile": profile, "state": build_state_payload(cfg)})
                return

            # /api/profiles/<id>/delete
            m_del = re.match(r"^/api/profiles/([^/]+)/delete$", path)
            if m_del:
                pid = urllib.parse.unquote(m_del.group(1))
                if cfg.get("active_profile_id") == pid:
                    self._send_json(
                        {"error": "Aktif profil silinemez. Önce başka bir profile geçin."}, 400
                    )
                    return
                profile = next((p for p in cfg["profiles"] if p["id"] == pid), None)
                if not profile:
                    self._send_json({"error": "Profil bulunamadı."}, 404)
                    return

                delete_files = bool(body.get("delete_files", False))
                removed_email = (profile.get("account_email") or "").strip() or None
                cfg["profiles"] = [p for p in cfg["profiles"] if p["id"] != pid]
                save_config(cfg)

                if delete_files:
                    pdir = Path(cfg["profiles_root"]) / pid
                    if pdir.exists() and pdir.is_dir():
                        shutil.rmtree(pdir, ignore_errors=True)
                    if removed_email:
                        still_used = any(
                            (p.get("account_email") or "").strip().lower()
                            == removed_email.lower()
                            for p in cfg["profiles"]
                        )
                        if not still_used:
                            vault_delete_credential(cfg, removed_email)

                self._send_json({"ok": True, "state": build_state_payload(cfg)})
                return

            self._send_json({"error": "Bilinmeyen endpoint."}, 404)
        except _BadRequestError as e:
            self._send_json({"error": str(e)}, e.status)
        except RuntimeError as e:
            self._send_json({"error": str(e)}, 409)
        except Exception as e:
            self._send_json({"error": f"Sunucu hatası: {e}"}, 500)


# ---------------------------------------------------------------------------
# Masaüstü entegrasyonu: tepsi modu, otomatik başlatma, tek örnek
# ---------------------------------------------------------------------------


class PanelHTTPServer(ThreadingHTTPServer):
    # Windows'ta SO_REUSEADDR, ikinci bir sürecin aynı porta sessizce
    # bağlanıp istekleri kapmasına izin verir; bunu kapatıyoruz.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def _safe_print(message: str) -> None:
    if sys.stdout is None:
        return
    try:
        sys.stdout.write(message + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _report_error(message: str) -> None:
    line = f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    if sys.stderr is not None:
        try:
            sys.stderr.write(line + "\n")
            sys.stderr.flush()
            return
        except Exception:
            pass
    try:
        with (BASE_DIR / "panel_error.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def panel_url() -> str:
    return f"http://{HOST}:{PORT}/"


def open_panel_in_browser() -> None:
    url = panel_url()
    if os.name == "nt":
        os.startfile(url)  # type: ignore[attr-defined]
    else:
        import webbrowser

        webbrowser.open(url)


def _open_panel_safely() -> None:
    try:
        open_panel_in_browser()
    except Exception as exc:
        _report_error(f"Panel tarayıcıda açılamadı: {exc}")


def _panel_is_reachable(timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _is_reset_expired(iso_str: str | None) -> bool:
    if not iso_str or not isinstance(iso_str, str):
        return False
    try:
        raw = iso_str.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return datetime.datetime.now(datetime.timezone.utc) >= dt.astimezone(
            datetime.timezone.utc
        )
    except (ValueError, TypeError):
        return False


def _tray_quota_badge(profile: dict) -> str:
    """Short quota hint for tray status/switch items (purely local, no network)."""
    lq = profile.get("live_quota")
    if isinstance(lq, dict) and lq.get("percent") is not None:
        pools = lq.get("pools")
        if isinstance(pools, list) and pools:
            effs: list[tuple[float, bool]] = []
            for pool in pools:
                if not isinstance(pool, dict):
                    continue
                if _is_reset_expired(pool.get("reset_at")):
                    effs.append((100.0, True))
                elif pool.get("percent") is not None:
                    try:
                        effs.append((float(pool["percent"]), False))
                    except (TypeError, ValueError):
                        pass
            if effs:
                min_pct, est = min(effs, key=lambda x: x[0])
                if est and min_pct >= 99.5:
                    return "~%100 Hazır"
                return f"%{min_pct:g}"
        if _is_reset_expired(lq.get("reset_at")):
            return "~%100 Hazır"
        try:
            return f"%{float(lq['percent']):g}"
        except (TypeError, ValueError):
            return ""
    manual_pct = profile.get("manual_quota_percent")
    if _is_reset_expired(profile.get("manual_reset_at")):
        return "~%100 Hazır"
    if manual_pct is not None:
        try:
            return f"%{float(manual_pct):g}"
        except (TypeError, ValueError):
            return ""
    return ""


def tray_status_line() -> str:
    """Tepsi menüsü/tooltip için hafif aktif hesap satırı (ağ/kota okumaz)."""
    try:
        cfg = load_config()
    except Exception:
        return ""
    active_id = cfg.get("active_profile_id")
    active = next(
        (p for p in cfg.get("profiles", []) if p.get("id") == active_id), None
    )
    if not active:
        return ""
    name = (active.get("name") or active_id or "").strip()
    if not name:
        return ""
    badge = _tray_quota_badge(active)
    return f"Aktif: {name} ({badge})" if badge else f"Aktif: {name}"


def tray_switch_targets() -> list[dict]:
    """Tepsi sağ tık menüsü için pasif hesap geçiş listesi (salt-okunur)."""
    try:
        cfg = load_config()
    except Exception:
        return []
    active_id = cfg.get("active_profile_id")
    targets: list[dict] = []
    for p in cfg.get("profiles", []):
        pid = p.get("id")
        if not pid or pid == active_id:
            continue
        name = (p.get("name") or pid).strip()
        email = (p.get("account_email") or "").strip() or None
        has_saved = bool(email and vault_has_credential(cfg, email))
        badge = _tray_quota_badge(p)
        if not has_saved:
            suffix = "Giriş gerekli"
        elif badge:
            suffix = badge
        else:
            suffix = "Kayıtlı"
        targets.append({"id": pid, "label": f"Geç: {name} ({suffix})"})
    return targets


def tray_switch_profile(profile_id: str) -> None:
    """Tepsi menüsünden tek tıkla güvenli hesap geçişi."""
    if not _SWITCH_LOCK.acquire(blocking=False):
        raise RuntimeError("Başka bir profil işlemi zaten devam ediyor.")
    try:
        cfg = load_config()
        graceful_switch_to_profile(cfg, profile_id)
    finally:
        _SWITCH_LOCK.release()


def tray_launch_antigravity() -> None:
    cfg = load_config()
    launch_antigravity(cfg)


def tray_can_exit() -> str | None:
    # Hesap geçişi / yedekleme sürerken tepsi çıkışı süreci yarıda kesmesin.
    if _SWITCH_LOCK.locked():
        return (
            "Şu anda hesap/profil işlemi sürüyor.\n"
            "Lütfen işlem tamamlandıktan sonra tekrar deneyin."
        )
    return None


def _signal_or_open_existing(open_panel: bool) -> None:
    signaled = tray.signal_existing_instance(show_panel=open_panel)
    if open_panel and not signaled and _panel_is_reachable():
        _open_panel_safely()


def _run_tray_mode(open_panel: bool = False) -> int:
    instance = tray.SingleInstance()
    if not instance.acquire():
        # Zaten çalışan bir tepsi örneği var: paneli öne getir ve çık.
        _signal_or_open_existing(open_panel)
        return 0

    cfg = load_config()
    # Hesap-only geçiş yükseltmesi sonrası aktif profili gerçek oturuma bağla.
    try:
        sync_active_credential(cfg)
    except Exception:
        pass

    try:
        server = PanelHTTPServer((HOST, PORT), PanelHandler)
    except OSError as exc:
        instance.release()
        if _panel_is_reachable():
            if open_panel:
                _open_panel_safely()
            return 0
        _report_error(f"Panel sunucusu {HOST}:{PORT} portuna bağlanamadı: {exc}")
        if sys.stdout is None:
            tray.show_message_box(
                f"Antigravity Paneli {HOST}:{PORT} portunda başlatılamadı.\n\n{exc}"
            )
        return 1

    server_thread = threading.Thread(
        target=server.serve_forever, name="panel-http", daemon=True
    )
    server_thread.start()
    # Boşta tepsi sürecinin çalışma kümesini küçült (tek seferlik).
    tray.trim_working_set()

    def on_tray_exit() -> None:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
        instance.release()

    if open_panel:
        _open_panel_safely()

    app = tray.TrayApplication(
        on_open_panel=open_panel_in_browser,
        on_launch_antigravity=tray_launch_antigravity,
        on_exit=on_tray_exit,
        get_status_line=tray_status_line,
        get_switch_targets=tray_switch_targets,
        on_switch_profile=tray_switch_profile,
        can_exit=tray_can_exit,
    )
    try:
        _safe_print(
            f"Antigravity Hesap & Kota Paneli sistem tepsisinde calisiyor: {panel_url()}"
        )
        return app.run()
    except Exception as exc:
        # Tepsi kurulamazsa bile sunucu arka planda ayakta kalsın.
        _report_error(
            f"Tepsi simgesi başlatılamadı, sunucu arka planda çalışmaya devam ediyor: {exc}"
        )
        try:
            while server_thread.is_alive():
                server_thread.join(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            on_tray_exit()
        return 0


def _run_console_mode(open_panel: bool = False) -> int:
    cfg = load_config()
    try:
        sync_active_credential(cfg)
    except Exception:
        pass
    server = PanelHTTPServer((HOST, PORT), PanelHandler)
    if open_panel:
        def _delayed_open() -> None:
            time.sleep(0.4)
            _open_panel_safely()

        threading.Thread(target=_delayed_open, name="panel-open", daemon=True).start()
    _safe_print(f"Antigravity Hesap & Kota Paneli calisiyor: {panel_url()}")
    _safe_print("Durdurmak icin Ctrl+C tusuna basin.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _safe_print("\nKapatiliyor...")
    finally:
        server.server_close()
    return 0


def main() -> None:
    args = set(sys.argv[1:])
    open_panel = "--open" in args
    if tray.IS_WINDOWS and "--no-tray" not in args:
        raise SystemExit(_run_tray_mode(open_panel=open_panel))
    raise SystemExit(_run_console_mode(open_panel=open_panel))


if __name__ == "__main__":
    main()
