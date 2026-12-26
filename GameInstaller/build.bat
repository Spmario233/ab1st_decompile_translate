@echo off
rem ---------------------------------------------------------------------------
rem Build GameInstaller stub.exe (32-bit native Win32, static CRT /MT) via MSVC.
rem Run from anywhere; paths are derived from this script's location.
rem ---------------------------------------------------------------------------
setlocal

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "SRC=%ROOT%\src"
set "BUILD=%ROOT%\build"

if not exist "%BUILD%" mkdir "%BUILD%"

rem ---- locate Visual Studio ------------------------------------------------
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" (
  echo [GameInstaller] vswhere.exe not found at "%VSWHERE%"
  exit /b 1
)
for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VSPATH=%%i"
if not defined VSPATH (
  echo [GameInstaller] no Visual Studio installation with C++ tools found
  exit /b 1
)
echo [GameInstaller] VS: %VSPATH%

call "%VSPATH%\VC\Auxiliary\Build\vcvars32.bat" >nul
if errorlevel 1 (
  echo [GameInstaller] vcvars32.bat failed
  exit /b 1
)

echo [GameInstaller] Compiling resources...
rc /nologo /c 65001 /i "%SRC%" /fo "%BUILD%\installer.res" "%SRC%\installer.rc"
if errorlevel 1 (
  echo [GameInstaller] FAILED: rc installer.rc
  exit /b 1
)
rc /nologo /c 65001 /i "%SRC%" /fo "%BUILD%\uninstaller.res" "%SRC%\uninstaller.rc"
if errorlevel 1 (
  echo [GameInstaller] FAILED: rc uninstaller.rc
  exit /b 1
)

set "CFLAGS=/nologo /c /W3 /O2 /MT /EHsc /std:c++17 /DNDEBUG /DUNICODE /D_UNICODE /D_CRT_SECURE_NO_WARNINGS /D_WIN32_WINNT=0x0601 /DWINVER=0x0601 /wd4819 /utf-8 /I"%SRC%""

echo [GameInstaller] Compiling C++ sources...
cl %CFLAGS% /Fo"%BUILD%\\" "%SRC%\inflate.cpp" "%SRC%\crypto.cpp" "%SRC%\archive.cpp" "%SRC%\scanner.cpp" "%SRC%\shortcut.cpp" "%SRC%\uninstall_manifest.cpp" "%SRC%\main.cpp" "%SRC%\uninstaller.cpp"
if errorlevel 1 (
  echo [GameInstaller] FAILED: cl
  exit /b 1
)

echo [GameInstaller] Linking stub.exe...
link /nologo /SUBSYSTEM:WINDOWS /OPT:REF /OPT:ICF /MANIFEST:EMBED /MANIFESTUAC:NO /MANIFESTINPUT:"%SRC%\installer.manifest" /OUT:"%BUILD%\stub.exe" ^
     "%BUILD%\inflate.obj" "%BUILD%\crypto.obj" "%BUILD%\archive.obj" "%BUILD%\scanner.obj" "%BUILD%\shortcut.obj" "%BUILD%\uninstall_manifest.obj" "%BUILD%\main.obj" ^
     "%BUILD%\installer.res" ^
     user32.lib gdi32.lib comctl32.lib msimg32.lib shell32.lib ole32.lib uuid.lib advapi32.lib bcrypt.lib
if errorlevel 1 (
  echo [GameInstaller] FAILED: link stub.exe
  exit /b 1
)

echo [GameInstaller] Linking uninstaller.exe...
link /nologo /SUBSYSTEM:WINDOWS /OPT:REF /OPT:ICF /MANIFEST:EMBED /MANIFESTUAC:NO /MANIFESTINPUT:"%SRC%\uninstaller.manifest" /OUT:"%BUILD%\uninstaller.exe" ^
     "%BUILD%\inflate.obj" "%BUILD%\uninstall_manifest.obj" "%BUILD%\uninstaller.obj" ^
     "%BUILD%\uninstaller.res" ^
     user32.lib gdi32.lib comctl32.lib msimg32.lib shell32.lib advapi32.lib
if errorlevel 1 (
  echo [GameInstaller] FAILED: link uninstaller.exe
  exit /b 1
)

echo [GameInstaller] Built stub: %BUILD%\stub.exe
echo [GameInstaller] Built uninstaller: %BUILD%\uninstaller.exe
endlocal
exit /b 0
