@echo off
setlocal
rem Build read-only multi-printer Bambu telemetry collector with MSVC /MD matching bambu_networking.dll ABI.
cd /d "%~dp0"
set "OUT_EXE=%~1"
if "%OUT_EXE%"=="" set "OUT_EXE=%LOCALAPPDATA%\labmem-print-ops\bambu_fleet_collector.exe"
for %%I in ("%OUT_EXE%") do set "OUT_DIR=%%~dpI"
if not exist "%OUT_DIR%" mkdir "%OUT_DIR%"

where cl >nul 2>nul
if errorlevel 1 goto setup_vs
goto do_build

:setup_vs
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" set "VSWHERE=C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"
for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -property installationPath`) do set "VSDIR=%%i"
call "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" >nul

:do_build
set "OBJ_DIR=%TEMP%\labmem_print_ops_obj"
if not exist "%OBJ_DIR%" mkdir "%OBJ_DIR%"

cl /nologo /std:c++17 /EHsc /O2 /MD /utf-8 /W3 /DUNICODE /D_UNICODE bambu_fleet_collector.cpp /Fe:"%OUT_EXE%" /Fo:"%OBJ_DIR%\bambu_fleet_collector.obj"
exit /b %errorlevel%
