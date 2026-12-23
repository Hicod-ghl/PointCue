@echo off
setlocal
cd /d "%~dp0"
if not defined VSCMD_ARG_TGT_ARCH (
    call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul
    if errorlevel 1 exit /b 1
)
cl /nologo /O2 /MT /LD /W4 /Fo"%TEMP%\PointCuePointer.obj" pointer.cpp user32.lib /link /OUT:PointCuePointer.dll /IMPLIB:"%TEMP%\PointCuePointer.lib"
