@echo off
rem Lance le logiciel. Si l'executable est absent, l'installe depuis les sources (Python requis).
setlocal
cd /d "%~dp0"

if exist "BancPuissance\BancPuissance.exe" (
    start "" "BancPuissance\BancPuissance.exe"
    exit /b 0
)

cd logiciel
if not exist ".venv\Scripts\pythonw.exe" (
    where python >nul 2>nul
    if errorlevel 1 (
        echo Python est introuvable. Installez-le depuis https://www.python.org puis relancez.
        pause
        exit /b 1
    )
    echo Premiere utilisation : installation des composants, quelques minutes...
    python -m venv .venv
    if errorlevel 1 goto echec
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto echec
)
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:echec
echo L'installation a echoue : verifiez la connexion Internet, puis relancez.
pause
exit /b 1
