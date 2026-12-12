@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if "%~1"=="" goto :run_gui
if /i "%~1"=="gui" if "%~2"=="" goto :run_gui
goto :run_cli

:run_gui
call :find_gui_python
if not defined _PY_EXE (
    echo [Error] Python 3 interpreter not found. 1>&2
    exit /b 1
)
if defined _PY_ARGS (
    start "" "%_PY_EXE%" %_PY_ARGS% "%~dp0main.py"
) else (
    start "" "%_PY_EXE%" "%~dp0main.py"
)
exit /b 0

:run_cli
call :find_cli_python
if not defined _PY_EXE (
    echo [Error] Python 3 interpreter not found. 1>&2
    exit /b 1
)
if defined _PY_ARGS (
    "%_PY_EXE%" %_PY_ARGS% "%~dp0main.py" %*
) else (
    "%_PY_EXE%" "%~dp0main.py" %*
)
exit /b %errorlevel%

:find_gui_python
set "_PY_EXE="
set "_PY_ARGS="
for %%D in (".venv\Scripts" "venv\Scripts") do (
    if exist "%~dp0%%~D\pythonw.exe" (
        set "_PY_EXE=%~dp0%%~D\pythonw.exe"
        exit /b 0
    )
    if exist "%~dp0%%~D\python.exe" (
        set "_PY_EXE=%~dp0%%~D\python.exe"
        exit /b 0
    )
)
call :find_non_store pythonw.exe ""
if defined _PY_EXE exit /b 0
call :find_non_store pyw.exe "-3"
if defined _PY_EXE exit /b 0
call :find_cli_python
exit /b 0

:find_cli_python
set "_PY_EXE="
set "_PY_ARGS="
for %%D in (".venv\Scripts" "venv\Scripts") do (
    if exist "%~dp0%%~D\python.exe" (
        set "_PY_EXE=%~dp0%%~D\python.exe"
        exit /b 0
    )
)
call :find_non_store python.exe ""
if defined _PY_EXE exit /b 0
call :find_non_store py.exe "-3"
exit /b 0

:find_non_store
for /f "delims=" %%I in ('where %~1 2^>nul') do (
    call :check_not_windowsapps "%%I"
    if defined _IS_REAL_PY (
        set "_PY_EXE=%%I"
        set "_PY_ARGS=%~2"
        exit /b 0
    )
)
exit /b 1

:check_not_windowsapps
set "_IS_REAL_PY="
set "_CHK_VAL=%~1"
setlocal enabledelayedexpansion
if /i "!_CHK_VAL:\Microsoft\WindowsApps\=!"=="!_CHK_VAL!" (
    endlocal
    set "_IS_REAL_PY=1"
    exit /b 0
)
endlocal
exit /b 0
