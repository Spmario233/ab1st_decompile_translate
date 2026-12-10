@echo off
setlocal
pushd "%~dp0"

if not exist "binary\1st_beat" mkdir "binary\1st_beat"

echo [compile_exe] Injecting translated strings into SiglusEngine_CHS_RECOMPILE.exe...
python SiglusEngine\import_strings.py SiglusEngine\SiglusEngine_CHS_RECOMPILE.exe SiglusEngine\SiglusEngine.txt binary\1st_beat\SiglusEngine_CHS_RECOMPILE.exe
if errorlevel 1 (
  echo [compile_exe] FAILED: import_strings.py
  goto :fail
)

echo.
echo [compile_exe] Building SiglusMovieFF.dll...
call SiglusMovieFF\build.bat
if errorlevel 1 (
  echo [compile_exe] FAILED: SiglusMovieFF\build.bat
  goto :fail
)

echo.
echo [compile_exe] Copying SiglusMovieFF.dll to binary\1st_beat\...
copy /y "SiglusMovieFF\dist\SiglusMovieFF.dll" "binary\1st_beat\SiglusMovieFF.dll"
if errorlevel 1 (
  echo [compile_exe] FAILED: copy SiglusMovieFF.dll
  goto :fail
)

echo.
echo [compile_exe] Resetting binary\ integrity level to Medium...
icacls "binary" /setintegritylevel "(OI)(CI)Medium" /Q >nul 2>&1
icacls "binary\*" /setintegritylevel Medium /T /C /Q >nul 2>&1

echo.
echo [compile_exe] OK
popd
endlocal
pause
exit /b 0

:fail
popd
endlocal
pause
exit /b 1
