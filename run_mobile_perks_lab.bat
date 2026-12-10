@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1
title Microsoft Rewards Farmer - Mobile Perks Lab

:: Parse wrapper-only flag (--no-pause) and forward all remaining flags to read_to_earn_lab.py
set "NO_PAUSE=0"
set "EXTRA_ARGS="
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--no-pause" (
    set "NO_PAUSE=1"
) else (
    set "EXTRA_ARGS=!EXTRA_ARGS! %1"
)
shift
goto :parse_args
:args_done

cd /d "%~dp0"

echo ======================================================
echo       MICROSOFT REWARDS - MOBILE PERKS LAB
echo         Daily Check-In + Read-to-Earn
echo ======================================================
echo.

if not exist "read_to_earn_lab.py" (
    color 0C
    echo [ERROR] Could not find read_to_earn_lab.py in "%~dp0"
    call :maybe_pause
    exit /b 1
)

:: Detect Python in required order:
:: 1. %~dp0venv\Scripts\python.exe
:: 2. %~dp0..\rewards-farmer\venv\Scripts\python.exe
:: 3. python on PATH
set "PYTHON_EXE="
if exist "%~dp0venv\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0venv\Scripts\python.exe"
) else if exist "%~dp0..\rewards-farmer\venv\Scripts\python.exe" (
    set "PYTHON_EXE=%~dp0..\rewards-farmer\venv\Scripts\python.exe"
) else (
    for /f "delims=" %%p in ('where python 2^>nul') do (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%p"
    )
)

if not defined PYTHON_EXE (
    color 0C
    echo [ERROR] Python executable not found!
    echo Checked:
    echo   1. %~dp0venv\Scripts\python.exe
    echo   2. %~dp0..\rewards-farmer\venv\Scripts\python.exe
    echo   3. python on PATH
    call :maybe_pause
    exit /b 1
)

echo [OK] Python: !PYTHON_EXE!
echo.

"!PYTHON_EXE!" read_to_earn_lab.py!EXTRA_ARGS!
set "RUN_EXIT=!errorlevel!"

echo.
if "!RUN_EXIT!"=="0" (
    echo [OK] Mobile Perks Lab finished successfully.
) else (
    echo [WARNING] Mobile Perks Lab exited with code !RUN_EXIT!.
)

call :maybe_pause
exit /b !RUN_EXIT!

:maybe_pause
if "!NO_PAUSE!"=="0" pause
goto :eof
