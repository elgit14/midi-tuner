@echo off
cd /d "%~dp0"
echo Comprobando Python...
where python >nul 2>nul
if errorlevel 1 (
  where py >nul 2>nul
  if errorlevel 1 (
    echo No se encontro Python. Instalalo desde https://www.python.org/downloads/ y marca "Add Python to PATH".
    pause
    exit /b 1
  )
  set PY=py
) else (
  set PY=python
)
%PY% --version
echo Instalando dependencias (solo la primera vez tarda)...
%PY% -m pip install -r requirements.txt
echo Abriendo MIDI Tuner...
%PY% midi_tuner.py
if errorlevel 1 pause
