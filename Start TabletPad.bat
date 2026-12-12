@echo off
title TabletPad
cd /d "%~dp0"
echo Starting TabletPad... > startup_log.txt

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
echo Python command: %PY% >> startup_log.txt

if not defined PY (
  echo PYTHON NOT FOUND >> startup_log.txt
  echo.
  echo Python is not installed on this PC.
  echo Install it from python.org and tick "Add python.exe to PATH".
  echo.
  pause
  exit /b
)

%PY% -c "import sys" >nul 2>nul || (
  echo PYTHON NOT WORKING >> startup_log.txt
  echo.
  echo Python is not installed properly. Install Python 3 from python.org
  echo and tick "Add python.exe to PATH" on the first screen.
  echo.
  pause
  exit /b
)
%PY% --version >> startup_log.txt 2>&1
rem Install the add-ons for PC Vitals and the volume dials if the lib folder is missing
if not exist "%~dp0lib\psutil" (
  %PY% -c "import psutil, pycaw" >nul 2>nul || (
    echo Installing add-ons, one time only - please wait...
    %PY% -m pip install --user --quiet psutil pycaw >> startup_log.txt 2>&1
  )
)
rem Start LibreHardwareMonitor (for CPU temperature) if it is not already running
set "LHM=%~dp0LibreHardwareMonitor\LibreHardwareMonitor.exe"
if not exist "%LHM%" set "LHM=%~dp0..\LibreHardwareMonitor\LibreHardwareMonitor.exe"
if exist "%LHM%" (
  tasklist /FI "IMAGENAME eq LibreHardwareMonitor.exe" | find /I "LibreHardwareMonitor.exe" >nul || (
    echo Starting LibreHardwareMonitor for CPU temperature - click Yes if Windows asks.
    start "" "%LHM%"
  )
)

%PY% -u tabletpad.py %*
echo Program ended with code %errorlevel% >> startup_log.txt
echo.
echo TabletPad stopped. If something went wrong, open startup_log.txt to see why.
pause
