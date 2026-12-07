@echo off
setlocal
pushd "%~dp0"

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

echo [compile_installer] Step 1/2: Building GameInstaller stub.exe...
call GameInstaller\build.bat
if errorlevel 1 (
  echo [compile_installer] FAILED: GameInstaller\build.bat
  goto :fail
)

echo.
echo [compile_installer] Step 2/2: Packing binary\ into single-file installer EXE...
python GameInstaller\pack.py
if errorlevel 1 (
  echo [compile_installer] FAILED: GameInstaller\pack.py
  goto :fail
)

echo.
echo [compile_installer] OK: GameInstaller\dist\AngelBeats_1st_beat_CHS_Setup.exe
popd
if "%NO_PAUSE%"=="0" pause
endlocal
exit /b 0

:fail
popd
if "%NO_PAUSE%"=="0" pause
endlocal
exit /b 1
