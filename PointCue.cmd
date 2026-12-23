@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "ENVROOT=%USERPROFILE%\Miniconda3"
if exist "%ENVROOT%\pythonw.exe" (
    set "PATH=%ENVROOT%;%ENVROOT%\Library\bin;%ENVROOT%\Scripts;%PATH%"
    if "%~1"=="" (
        start "" "%ENVROOT%\pythonw.exe" -B "%~dp0supervisor.py"
    ) else (
        start "" "%ENVROOT%\pythonw.exe" -B "%~dp0supervisor.py" --regroup "%~f1"
    )
) else (
    if "%~1"=="" (
        python -B "%~dp0supervisor.py"
    ) else (
        python -B "%~dp0supervisor.py" --regroup "%~f1"
    )
    if errorlevel 1 pause
)
