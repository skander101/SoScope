@echo off
setlocal EnableDelayedExpansion
title SOScope - wkhtmltopdf auto-installer

REM --- self-elevate: the NSIS installer needs admin ---
net session >nul 2>&1
if not %errorlevel%==0 (
    echo Requesting administrator privileges...
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)

set "WKT_URL=https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6-1/wkhtmltox-0.12.6-1.msvc2015-win64.exe"
set "WKT_EXE=%TEMP%\wkhtmltox-0.12.6-1.msvc2015-win64.exe"

echo Checking for existing wkhtmltopdf...
where wkhtmltopdf >nul 2>&1
if not errorlevel 1 (
    echo OK: wkhtmltopdf is already available -
    wkhtmltopdf -V
    exit /b 0
)

if not exist "%WKT_EXE%" (
    echo Downloading wkhtmltopdf 0.12.6...
    curl -L --fail --silent --show-error --retry 3 --output "%WKT_EXE%" "%WKT_URL%"
    if errorlevel 1 (
        echo ERROR: download failed.
        exit /b 1
    )
)

echo Installing (silent)...
"%WKT_EXE%" /S
if errorlevel 1 (
    echo ERROR: installer failed with code %errorlevel%.
    exit /b 1
)

set "WKT_BIN="
for %%D in ("%ProgramFiles%\wkhtmltopdf\bin" "%ProgramFiles(x86)%\wkhtmltopdf\bin") do (
    if exist "%%~D\wkhtmltopdf.exe" set "WKT_BIN=%%~D"
)
if not defined WKT_BIN (
    echo ERROR: wkhtmltopdf.exe not found after install.
    exit /b 1
)

echo Installed to: %WKT_BIN%

REM --- add to USER PATH (idempotent), safely handles spaces and long values ---
set "PSCMD=$d='%WKT_BIN%';$u=[Environment]::GetEnvironmentVariable('Path','User');if(-not $u){$u=''};if(($u -split ';') -notcontains $d){$v=($u.TrimEnd(';')+';'+$d).TrimStart(';');[Environment]::SetEnvironmentVariable('Path',$v,'User');Write-Host 'Added to user PATH.'}else{Write-Host 'Already on user PATH.'}"
powershell -NoProfile -ExecutionPolicy Bypass -Command "%PSCMD%"
if errorlevel 1 (
    echo ERROR: could not update PATH.
    exit /b 1
)

REM make it visible to the rest of this session
set "PATH=%PATH%;%WKT_BIN%"

echo.
echo Verifying:
wkhtmltopdf -V

echo.
REM --- verify / install Python so its built-in sqlite3 module is available ---
echo Checking for Python...
where python >nul 2>&1
if errorlevel 1 (
    echo Python not found - downloading Python 3.12...
    set "PY_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
    set "PY_EXE=%TEMP%\python-3.12.10-amd64.exe"
    curl -L --fail --silent --show-error --retry 3 --output "!PY_EXE!" "!PY_URL!"
    if errorlevel 1 (
        echo ERROR: Python download failed.
        exit /b 1
    )
    echo Installing Python (silent, with PATH)...
    "!PY_EXE!" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
    if errorlevel 1 (
        echo ERROR: Python installer failed with code !errorlevel!.
        exit /b 1
    )
    REM make the freshly installed Python visible to this session
    set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;%PATH%"
)

echo Checking for Python sqlite3 module...
python -c "import sqlite3; print('OK: sqlite3 %s' % sqlite3.sqlite_version)"
if errorlevel 1 (
    echo WARNING: Python sqlite3 module is unavailable.
    echo Repairs/installs Python x86_64 3.10+ with its standard library, then re-run this script.
    exit /b 1
)

echo.
echo Done. Open a new terminal so all apps see the updated PATH.
endlocal