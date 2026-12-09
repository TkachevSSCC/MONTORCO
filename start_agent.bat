@echo off
setlocal EnableExtensions
title MONTORCO CO2 sensor agent setup

set "BASE=https://eco.curxtor.ru/co2"
set "DIR=%ProgramData%\MONTORCO-Agent"
set "LOG=%ProgramData%\MONTORCO-Agent\agent.log"
set "PYTHON="

rem The agent is registered for all Windows users and needs administrator rights.
fltmc >nul 2>nul
if errorlevel 1 (
  echo Requesting administrator rights...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b 0
)

if not exist "%DIR%" mkdir "%DIR%" >nul 2>nul
if not exist "%DIR%" goto :setup_error
copy /y "%~f0" "%DIR%\start_agent.bat" >nul
if errorlevel 1 goto :setup_error
cd /d "%DIR%"
if errorlevel 1 goto :setup_error
echo MONTORCO agent setup >"%LOG%"

echo [1/5] Checking Python 3...
echo [1/5] Checking Python 3...>>"%LOG%"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 --version >>"%LOG%" 2>&1
  if not errorlevel 1 set "PYTHON=py -3"
)
if not defined PYTHON (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys; raise SystemExit(sys.version_info.major != 3)" >>"%LOG%" 2>&1
    if not errorlevel 1 set "PYTHON=python"
  )
)
if not defined PYTHON call :install_python
if not defined PYTHON goto :setup_error

echo [2/5] Downloading agent...
echo [2/5] Downloading agent...>>"%LOG%"
echo [2a/5] Downloading remote_agent.py from %BASE%...>>"%LOG%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing '%BASE%/remote_agent.py' -OutFile '%DIR%\remote_agent.py' -TimeoutSec 30; if (!(Test-Path -LiteralPath '%DIR%\remote_agent.py') -or (Get-Item -LiteralPath '%DIR%\remote_agent.py').Length -eq 0) { throw 'Downloaded agent file is missing or empty' }" >>"%LOG%" 2>&1
if errorlevel 1 (
  echo Could not download remote_agent.py. Check your connection and the log: "%LOG%"
  goto :setup_error
)

echo [3/5] Preparing Python environment...
echo [3/5] Preparing Python environment...>>"%LOG%"
if not exist ".venv\Scripts\python.exe" (
  %PYTHON% -m venv .venv >>"%LOG%" 2>&1
  if errorlevel 1 goto :setup_error
)

echo [4/5] Installing USB support (may take a minute)...
echo [4/5] Installing USB support...>>"%LOG%"
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check hidapi >>"%LOG%" 2>&1
if errorlevel 1 goto :setup_error

echo Checking connected sensor readings...
echo Checking connected sensor readings...>>"%LOG%"
".venv\Scripts\python.exe" remote_agent.py --show-readings 20 >>"%LOG%" 2>&1
set "SENSOR_CHECK_RESULT=%ERRORLEVEL%"
type "%LOG%"
if not "%SENSOR_CHECK_RESULT%"=="0" (
  echo Sensor check failed. See the output above and "%LOG%".
  goto :setup_error
)

echo [5/6] Registering agent to start with Windows...
echo [5/6] Registering agent to start with Windows...>>"%LOG%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $python=Join-Path '%DIR%' '.venv\Scripts\pythonw.exe'; $agent=Join-Path '%DIR%' 'remote_agent.py'; $command='"' + $python + '" "' + $agent + '" --url %BASE%'; $key='HKLM:\Software\Microsoft\Windows\CurrentVersion\Run'; Set-ItemProperty -LiteralPath $key -Name 'MONTORCO CO2 Agent' -Value $command; if (Get-ScheduledTask -TaskName 'MONTORCO CO2 Agent' -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName 'MONTORCO CO2 Agent' -Confirm:$false }; Write-Output 'Agent registered to start for every Windows user at sign-in.'"
if errorlevel 1 goto :setup_error

echo Configuring power settings for continuous USB readings...
echo Configuring power settings for continuous USB readings...>>"%LOG%"
powercfg /change standby-timeout-ac 0 >>"%LOG%" 2>&1
powercfg /setacvalueindex SCHEME_CURRENT SUB_USB USBSELECTIVE 0 >>"%LOG%" 2>&1
powercfg /setactive SCHEME_CURRENT >>"%LOG%" 2>&1
if errorlevel 1 (
  echo Could not configure power settings. Check the log: "%LOG%"
  goto :setup_error
)

echo [6/6] Starting agent in background...
echo [6/6] Starting agent in background...>>"%LOG%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $python=Join-Path '%DIR%' '.venv\Scripts\pythonw.exe'; $agent=Join-Path '%DIR%' 'remote_agent.py'; $running=Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $python -and $_.CommandLine -match [regex]::Escape($agent) }; if ($running) { Write-Output ('Agent is already running as process ' + $running[0].ProcessId) } else { $process=Start-Process -FilePath $python -ArgumentList @('"' + $agent + '"', '--url', '%BASE%') -WorkingDirectory '%DIR%' -PassThru; Start-Sleep -Seconds 2; $process.Refresh(); if ($process.HasExited) { throw ('Agent exited immediately with code ' + $process.ExitCode) }; Write-Output ('Started agent process ' + $process.Id) }"
if errorlevel 1 goto :setup_error
echo Agent started in the current user session. It will start automatically when any user signs in.
echo Agent started in the current user session.>>"%LOG%"
timeout /t 3 /nobreak >nul
exit /b 0

:install_python
echo Python 3 is missing. Installing it automatically...
where winget >nul 2>nul
if not errorlevel 1 (
  echo Trying installation with winget...
  winget install --id Python.Python.3.12 --exact --scope machine --accept-package-agreements --accept-source-agreements >>"%LOG%" 2>&1
  if not errorlevel 1 (
    if exist "%ProgramFiles%\Python312\python.exe" set "PYTHON="%ProgramFiles%\Python312\python.exe""
    if not defined PYTHON (
      where py >nul 2>nul
      if not errorlevel 1 set "PYTHON=py -3"
    )
  )
)
if defined PYTHON exit /b 0

echo Installing Python using the official installer...
set "INSTALLER=%TEMP%\montorco-python-installer.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Invoke-WebRequest 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile '%INSTALLER%' -TimeoutSec 120" >>"%LOG%" 2>&1
if errorlevel 1 exit /b 0
"%INSTALLER%" /quiet InstallAllUsers=1 PrependPath=1 Include_test=0 Include_launcher=1 >>"%LOG%" 2>&1
if errorlevel 1 exit /b 0
if exist "%ProgramFiles%\Python312\python.exe" set "PYTHON="%ProgramFiles%\Python312\python.exe""
exit /b 0

:setup_error
echo Setup failed. See "%LOG%" for details.
pause
exit /b 1
