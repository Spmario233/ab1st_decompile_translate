cd GameLauncher\

pyinstaller "jpy-rate-updater.spec"

cd ..\

copy "GameLauncher\dist\JPYRateUpdater.exe" "binary\GameLauncher.exe" /Y

icacls "binary" /setintegritylevel "(OI)(CI)Medium" /Q >nul 2>&1
icacls "binary\*" /setintegritylevel Medium /T /C /Q >nul 2>&1

pause