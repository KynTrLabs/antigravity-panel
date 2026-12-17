#!/usr/bin/env python3
"""
Windows sistem tepsisi (tray), tek örnek koruması ve otomatik başlatma.
Sıfır dış bağımlılık: yalnızca Python standart kütüphanesi + Win32 ctypes.

Panelin arka planda düşük RAM ile çalışması için:
  - ayrı süreç/alt süreç yoktur (tek pythonw.exe süreci),
  - tepsi mesaj döngüsü olay tabanlıdır (GetMessageW bloklar, CPU tüketmez),
  - otomatik başlatma HKCU\\...\\Run kaydına pythonw.exe ile yazılır (konsol yok).
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path
from typing import Callable

IS_WINDOWS = os.name == "nt"

APP_NAME = "AntigravityPanel"
WINDOW_CLASS = "AntigravityPanelTrayWnd"
WINDOW_TITLE = "Antigravity Hesap & Kota Paneli"
MUTEX_NAME = "Local\\AntigravityPanelTray_v1"
ICON_PATH = Path(__file__).resolve().parent / "assets" / "panel.ico"
DEFAULT_SCRIPT_PATH = Path(__file__).resolve().parent / "server.py"

AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "AntigravityPanel"

ERROR_ALREADY_EXISTS = 183

# Tray callback / custom window messages
WM_APP = 0x8000
WM_TRAY_CALLBACK = WM_APP + 1
WM_SHOW_PANEL = WM_APP + 2
WM_NULL = 0x0000
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

# Shell_NotifyIconW
NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

# Menü
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MF_CHECKED = 0x00000008
MF_GRAYED = 0x00000001
MF_DISABLED = 0x00000002
MF_DEFAULT = 0x00001000
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080

MENU_OPEN_PANEL = 1001
MENU_LAUNCH_ANTIGRAVITY = 1002
MENU_TOGGLE_AUTOSTART = 1003
MENU_EXIT = 1004
MENU_SWITCH_BASE = 2000
MENU_SWITCH_MAX = 2050

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXSMICON = 49
SM_CYSMICON = 50
IDI_APPLICATION = 32512
IDC_ARROW = 32512

MB_OK = 0x00000000
MB_ICONERROR = 0x00000010
MB_ICONWARNING = 0x00000030
MB_SETFOREGROUND = 0x00010000

if IS_WINDOWS:
    from ctypes import wintypes

    import winreg

    LRESULT = ctypes.c_ssize_t
    UINT_PTR = ctypes.c_size_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wintypes.HICON),
        ]
else:  # pragma: no cover - Windows dışı geliştirme ortamı
    winreg = None


# ---------------------------------------------------------------------------
# Otomatik başlatma (HKCU\Software\Microsoft\Windows\CurrentVersion\Run)
# ---------------------------------------------------------------------------


def resolve_pythonw(exe_path: str | os.PathLike | None = None) -> Path:
    """python.exe verilmişse aynı klasördeki konsolsuz pythonw.exe'yi seçer."""
    exe = Path(exe_path or sys.executable)
    if exe.name.lower() == "python.exe":
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return candidate
    return exe


def expected_autostart_command(
    script_path: str | os.PathLike | None = None,
    pythonw_path: str | os.PathLike | None = None,
) -> str:
    script = Path(script_path or DEFAULT_SCRIPT_PATH).resolve()
    pythonw = resolve_pythonw(pythonw_path)
    # --tray: oturum açılışında tarayıcı açmadan yalnızca tepside başla.
    return f'"{pythonw}" "{script}" --tray'


def read_autostart_command(value_name: str = AUTOSTART_VALUE_NAME) -> str | None:
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0, winreg.KEY_READ
        ) as key:
            value, _kind = winreg.QueryValueEx(key, value_name)
            return value if isinstance(value, str) else None
    except FileNotFoundError:
        return None
    except OSError:
        return None


def is_autostart_enabled(
    script_path: str | os.PathLike | None = None,
    pythonw_path: str | os.PathLike | None = None,
) -> bool:
    """Kayıt defterindeki komut güncel pythonw + server.py ile eşleşiyor mu?"""
    if winreg is None:
        return False
    stored = read_autostart_command()
    if not stored:
        return False
    expected = expected_autostart_command(script_path, pythonw_path)
    return stored.strip().casefold() == expected.strip().casefold()


def autostart_enabled_safe() -> bool:
    """Durum yanıtları için: kayıt defteri hatası uygulamayı bozmaz."""
    try:
        return is_autostart_enabled()
    except OSError:
        return False


def set_autostart_enabled(
    enabled: bool,
    script_path: str | os.PathLike | None = None,
    pythonw_path: str | os.PathLike | None = None,
    value_name: str = AUTOSTART_VALUE_NAME,
) -> bool:
    """HKCU Run kaydını ekler/kaldırır. False yalnızca Windows dışında döner."""
    if winreg is None:
        return False
    if enabled:
        command = expected_autostart_command(script_path, pythonw_path)
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, command)
        return True
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, value_name)
    except FileNotFoundError:
        pass
    return True


# ---------------------------------------------------------------------------
# Tek örnek koruması (isimli mutex) + mevcut örneğe "paneli aç" sinyali
# ---------------------------------------------------------------------------


class SingleInstance:
    """Aynı anda tek tepsi/sunucu örneği çalışmasını sağlayan isimli mutex."""

    def __init__(self, name: str = MUTEX_NAME):
        self.name = name
        self._handle = None

    def acquire(self) -> bool:
        if not IS_WINDOWS:
            return True
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, self.name)
        err = ctypes.get_last_error()
        if not handle:
            # Mutex oluşturulamadıysa çalışmayı engelleme.
            return True
        if err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if not IS_WINDOWS or not self._handle:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(self._handle)
        self._handle = None


def signal_existing_instance(
    wait_seconds: float = 1.5, show_panel: bool = True
) -> bool:
    """Çalışan tepsi penceresini bulur; show_panel ise paneli öne getirtir."""
    if not IS_WINDOWS:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL

    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        hwnd = user32.FindWindowW(WINDOW_CLASS, None)
        if hwnd:
            if not show_panel:
                return True
            return bool(user32.PostMessageW(hwnd, WM_SHOW_PANEL, 0, 0))
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def trim_working_set() -> bool:
    """Boşta tepside beklerken çalışma kümesini (working set) küçültür."""
    if not IS_WINDOWS:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetProcessWorkingSetSize.argtypes = [
            wintypes.HANDLE,
            ctypes.c_size_t,
            ctypes.c_size_t,
        ]
        kernel32.SetProcessWorkingSetSize.restype = wintypes.BOOL
        handle = kernel32.GetCurrentProcess()
        return bool(
            kernel32.SetProcessWorkingSetSize(
                handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1)
            )
        )
    except Exception:
        return False


def show_message_box(text: str, title: str = WINDOW_TITLE, warning: bool = False) -> None:
    if not IS_WINDOWS:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        user32.MessageBoxW.restype = ctypes.c_int
        flags = (MB_ICONWARNING if warning else MB_ICONERROR) | MB_SETFOREGROUND
        user32.MessageBoxW(None, text, title, MB_OK | flags)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Tepsi menüsü modeli (saf fonksiyon: birim testleri için ayrı)
# ---------------------------------------------------------------------------


def build_menu_items(
    status_line: str | None,
    autostart_enabled: bool,
    switch_targets: list[dict] | None = None,
) -> list[dict]:
    """Tepsi sağ tık menüsünün platformdan bağımsız modelini üretir."""
    items: list[dict] = [
        {
            "kind": "item",
            "id": MENU_OPEN_PANEL,
            "label": "Paneli Aç",
            "default": True,
        },
        {
            "kind": "item",
            "id": MENU_LAUNCH_ANTIGRAVITY,
            "label": "Antigravity'yi Aç",
            "default": False,
        },
        {"kind": "sep"},
    ]
    if status_line:
        items.append(
            {"kind": "disabled", "id": 0, "label": status_line, "default": False}
        )
        items.append({"kind": "sep"})
    targets = [
        t
        for t in (switch_targets or [])
        if isinstance(t, dict) and t.get("id") and t.get("label")
    ][: MENU_SWITCH_MAX - MENU_SWITCH_BASE]
    if targets:
        for idx, target in enumerate(targets):
            items.append(
                {
                    "kind": "item",
                    "id": MENU_SWITCH_BASE + idx,
                    "label": str(target["label"]),
                    "profile_id": str(target["id"]),
                    "default": False,
                }
            )
        items.append({"kind": "sep"})
    items.extend(
        [
            {
                "kind": "check",
                "id": MENU_TOGGLE_AUTOSTART,
                "label": "PC açılışında otomatik başlat",
                "checked": bool(autostart_enabled),
                "default": False,
            },
            {"kind": "sep"},
            {"kind": "item", "id": MENU_EXIT, "label": "Çıkış", "default": False},
        ]
    )
    return items


# ---------------------------------------------------------------------------
# Win32 tepsi uygulaması (ctypes Shell_NotifyIconW + gizli pencere/mesaj döngüsü)
# ---------------------------------------------------------------------------


class TrayApplication:
    """Gizli Win32 penceresi + Shell_NotifyIconW tabanlı sistem tepsisi simgesi."""

    def __init__(
        self,
        *,
        on_open_panel: Callable[[], None],
        on_launch_antigravity: Callable[[], None],
        on_exit: Callable[[], None] | None = None,
        get_status_line: Callable[[], str | None] | None = None,
        get_switch_targets: Callable[[], list[dict]] | None = None,
        on_switch_profile: Callable[[str], None] | None = None,
        autostart_getter: Callable[[], bool] | None = None,
        autostart_setter: Callable[[bool], bool] | None = None,
        can_exit: Callable[[], str | None] | None = None,
        icon_path: str | os.PathLike = ICON_PATH,
        tooltip: str = WINDOW_TITLE,
    ):
        self._on_open_panel = on_open_panel
        self._on_launch_antigravity = on_launch_antigravity
        self._on_exit = on_exit
        self._get_status_line = get_status_line
        self._get_switch_targets = get_switch_targets
        self._on_switch_profile = on_switch_profile
        self._autostart_getter = autostart_getter or autostart_enabled_safe
        self._autostart_setter = autostart_setter or (
            lambda enabled: set_autostart_enabled(bool(enabled))
        )
        self._can_exit = can_exit
        self._icon_path = Path(icon_path)
        self._base_tooltip = tooltip[:127]
        self._menu_switch_map: dict[int, str] = {}

        self._hwnd = None
        self._hicon = None
        self._taskbar_created_msg = 0
        self._last_panel_open = 0.0
        self._wndproc = None
        self._user32 = None
        self._shell32 = None
        self._kernel32 = None

    # -- Win32 API hazırlığı -------------------------------------------------

    def _configure_apis(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32, self._shell32, self._kernel32 = user32, shell32, kernel32

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HANDLE
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = ctypes.c_ushort
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            ctypes.c_void_p,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.DefWindowProcW.restype = LRESULT
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            UINT_PTR,
            wintypes.LPCWSTR,
        ]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.MessageBoxW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.UINT,
        ]
        user32.MessageBoxW.restype = ctypes.c_int

        shell32.Shell_NotifyIconW.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(NOTIFYICONDATAW),
        ]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    def _load_icon(self):
        cx = self._user32.GetSystemMetrics(SM_CXSMICON) or 16
        cy = self._user32.GetSystemMetrics(SM_CYSMICON) or 16
        if self._icon_path.exists():
            hicon = self._user32.LoadImageW(
                None,
                str(self._icon_path),
                IMAGE_ICON,
                cx,
                cy,
                LR_LOADFROMFILE,
            )
            if hicon:
                return hicon
        return self._user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _make_nid(self, flags: int) -> "NOTIFYICONDATAW":
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        if flags & NIF_ICON:
            nid.hIcon = self._hicon
        return nid

    def _add_icon(self) -> bool:
        nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        nid.szTip = self._base_tooltip
        # Explorer oturum açılışta henüz hazır değilse kısa süre yeniden dene.
        for _ in range(10):
            if self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                return True
            time.sleep(0.2)
        return False

    def _remove_icon(self) -> None:
        if not self._hwnd:
            return
        nid = self._make_nid(0)
        self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _set_tooltip(self, text: str) -> None:
        if not self._hwnd:
            return
        nid = self._make_nid(NIF_TIP)
        nid.szTip = text[:127]
        self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # -- Pencere prosedürü ---------------------------------------------------

    def _window_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY_CALLBACK:
                if lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu(hwnd)
                elif lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._open_panel_throttled()
                return 0
            if msg == WM_SHOW_PANEL:
                self._open_panel_throttled()
                return 0
            if msg == WM_CLOSE:
                self._user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._remove_icon()
                self._user32.PostQuitMessage(0)
                return 0
            if self._taskbar_created_msg and msg == self._taskbar_created_msg:
                # Explorer yeniden başladıysa tepsi simgesini geri ekle.
                self._add_icon()
                return 0
        except Exception:
            return 0
        return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # -- Eylemler ------------------------------------------------------------

    def _safe_call(self, callback: Callable[[], None], error_title: str) -> None:
        try:
            callback()
        except Exception as exc:
            self._show_error(f"{error_title}:\n{exc}")

    def _show_error(self, message: str, warning: bool = False) -> None:
        if self._user32 is None:
            return
        flags = (MB_ICONWARNING if warning else MB_ICONERROR) | MB_SETFOREGROUND
        self._user32.MessageBoxW(
            self._hwnd, message, WINDOW_TITLE, MB_OK | flags
        )

    def _open_panel_throttled(self) -> None:
        # Tek tık ve çift tık aynı anda iki tarayıcı sekmesi açmasın.
        now = time.monotonic()
        if now - self._last_panel_open < 0.6:
            return
        self._last_panel_open = now
        self._safe_call(self._on_open_panel, "Panel açılamadı")

    def _status_line(self) -> str:
        if self._get_status_line is None:
            return ""
        try:
            return (self._get_status_line() or "").strip()
        except Exception:
            return ""

    def _switch_targets(self) -> list[dict]:
        if self._get_switch_targets is None:
            return []
        try:
            res = self._get_switch_targets()
            return res if isinstance(res, list) else []
        except Exception:
            return []

    def _handle_command(self, command: int) -> None:
        if command == MENU_OPEN_PANEL:
            self._open_panel_throttled()
        elif command == MENU_LAUNCH_ANTIGRAVITY:
            self._safe_call(
                self._on_launch_antigravity, "Antigravity başlatılamadı"
            )
        elif command in self._menu_switch_map:
            profile_id = self._menu_switch_map[command]
            if self._on_switch_profile is not None:
                import threading

                def _run_switch() -> None:
                    try:
                        self._on_switch_profile(profile_id)
                        status_line = self._status_line()
                        if status_line:
                            self._set_tooltip(f"{WINDOW_TITLE} — {status_line}")
                    except Exception as exc:
                        show_message_box(
                            f"Hesap değiştirilemedi:\n{exc}", warning=True
                        )

                threading.Thread(
                    target=_run_switch, name="tray-switch", daemon=True
                ).start()
        elif command == MENU_TOGGLE_AUTOSTART:
            try:
                new_value = not bool(self._autostart_getter())
                self._autostart_setter(new_value)
            except Exception as exc:
                self._show_error(f"Otomatik başlatma ayarı değiştirilemedi:\n{exc}")
        elif command == MENU_EXIT:
            if self._can_exit is not None:
                try:
                    reason = self._can_exit()
                except Exception:
                    reason = None
                if reason:
                    self._show_error(reason, warning=True)
                    return
            self._user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)

    def _show_menu(self, hwnd) -> None:
        user32 = self._user32
        status_line = self._status_line()
        if status_line:
            self._set_tooltip(f"{WINDOW_TITLE} — {status_line}")
        try:
            autostart_on = bool(self._autostart_getter())
        except Exception:
            autostart_on = False

        menu = user32.CreatePopupMenu()
        if not menu:
            return
        targets = self._switch_targets()
        menu_items = build_menu_items(status_line, autostart_on, targets)
        self._menu_switch_map = {
            int(item["id"]): str(item["profile_id"])
            for item in menu_items
            if "profile_id" in item
        }
        try:
            for item in menu_items:
                kind = item["kind"]
                if kind == "sep":
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                    continue
                flags = MF_STRING
                if kind == "check":
                    if item.get("checked"):
                        flags |= MF_CHECKED
                elif kind == "disabled":
                    flags |= MF_GRAYED | MF_DISABLED
                if item.get("default"):
                    flags |= MF_DEFAULT
                user32.AppendMenuW(menu, flags, item["id"], item["label"])

            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(hwnd)
            command = user32.TrackPopupMenu(
                menu,
                TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                point.x,
                point.y,
                0,
                hwnd,
                None,
            )
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)
        if command:
            self._handle_command(command)

    # -- Yaşam döngüsü -------------------------------------------------------

    def _setup(self) -> None:
        self._configure_apis()
        hinstance = self._kernel32.GetModuleHandleW(None)
        self._hicon = self._load_icon()
        self._wndproc = WNDPROC(self._window_proc)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndproc
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = hinstance
        wc.hIcon = self._hicon
        wc.hCursor = self._user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.hbrBackground = None
        wc.lpszMenuName = None
        wc.lpszClassName = WINDOW_CLASS
        wc.hIconSm = self._hicon

        ctypes.set_last_error(0)
        atom = self._user32.RegisterClassExW(ctypes.byref(wc))
        if not atom and ctypes.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
            raise OSError("Tepsi penceresi sınıfı kaydedilemedi.")

        hwnd = self._user32.CreateWindowExW(
            0,
            WINDOW_CLASS,
            WINDOW_TITLE,
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            raise OSError("Tepsi penceresi oluşturulamadı.")
        self._hwnd = hwnd
        self._taskbar_created_msg = self._user32.RegisterWindowMessageW(
            "TaskbarCreated"
        )
        if not self._add_icon():
            self._user32.DestroyWindow(hwnd)
            self._hwnd = None
            raise OSError("Sistem tepsisi simgesi eklenemedi.")

        status_line = self._status_line()
        if status_line:
            self._set_tooltip(f"{WINDOW_TITLE} — {status_line}")

    def _teardown(self) -> None:
        self._remove_icon()
        if self._hwnd and self._user32 is not None:
            self._user32.DestroyWindow(self._hwnd)
            self._hwnd = None
        if self._user32 is not None:
            self._user32.UnregisterClassW(WINDOW_CLASS, self._kernel32.GetModuleHandleW(None))

    def run(self) -> int:
        """Tepsi simgesini oluşturur ve kapanana kadar mesaj döngüsünü işletir."""
        if not IS_WINDOWS:
            raise OSError("Sistem tepsisi yalnızca Windows'ta desteklenir.")
        self._setup()
        try:
            msg = wintypes.MSG()
            while True:
                result = self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:  # 0 = WM_QUIT, -1 = hata
                    break
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._teardown()
        if self._on_exit is not None:
            try:
                self._on_exit()
            except Exception:
                pass
        return 0
