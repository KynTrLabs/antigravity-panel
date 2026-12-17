@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PORT=8765"
set "URL=http://127.0.0.1:%PORT%"

rem Panel arka planda sistem tepsisinde (pythonw, konsolsuz) calisir.
rem Zaten calisiyorsa ikinci kopya acilmaz; mevcut panel one getirilir.
where pythonw >nul 2>&1
if %ERRORLEVEL% EQU 0 (
    start "" pythonw "%~dp0server.py" --tray --open
    exit /b 0
)

where python >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo [HATA] Python bulunamadi. Lutfen Python 3.11+ kurulu oldugundan emin olun.
    pause
    exit /b 1
)

start "" /min python "%~dp0server.py" --tray --open
exit /b 0
