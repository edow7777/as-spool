@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "mode="
if "%~1"=="--app" set "mode=--app"
if "%~1"=="--no-open" set "mode=--no-open"
if not "%~1"=="" if not defined mode exit /b 2
if not "%~2"=="" exit /b 2
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
"%SystemRoot%\System32\where.exe" py.exe >nul 2>&1
if errorlevel 1 goto usepython
py.exe --list 2>nul | "%SystemRoot%\System32\findstr.exe" /L /C:"3.13" >nul
if errorlevel 1 goto usepython
py.exe -3.13 -B -X utf8 start.py open %mode%
goto result
:usepython
python -B -X utf8 start.py open %mode%
:result
if errorlevel 1 (
  echo Windows: check Python 3.13 and README.md.
  echo Without Python, open the HTML file inside the dot folder.
  if not "%mode%"=="--no-open" pause
  exit /b 1
)
exit /b 0
