@echo off
cd /d "%~dp0"
if not defined TVK_RELAY_BUILD_DIR set "TVK_RELAY_BUILD_DIR=%LOCALAPPDATA%\TVK Relay\build"
if not defined TVK_RELAY_RELEASES if defined TVK_RELAY_RELEASE_DIR set "TVK_RELAY_RELEASES=%TVK_RELAY_RELEASE_DIR%"
if not defined TVK_RELAY_RELEASES set "TVK_RELAY_RELEASES=%LOCALAPPDATA%\TVK Relay\releases"
if not defined TVK_RELAY_RELEASE_DIR set "TVK_RELAY_RELEASE_DIR=%TVK_RELAY_RELEASES%"
if not exist "%TVK_RELAY_BUILD_DIR%" mkdir "%TVK_RELAY_BUILD_DIR%"
if not exist "%TVK_RELAY_RELEASES%" mkdir "%TVK_RELAY_RELEASES%"
python -m venv "%TVK_RELAY_BUILD_DIR%\venv"
if errorlevel 1 exit /b 1
"%TVK_RELAY_BUILD_DIR%\venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 exit /b 1
"%TVK_RELAY_BUILD_DIR%\venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm --onefile --windowed --name tvk-relay --distpath "%TVK_RELAY_BUILD_DIR%\dist" --workpath "%TVK_RELAY_BUILD_DIR%\work" --specpath "%TVK_RELAY_BUILD_DIR%\spec" agent.py
if errorlevel 1 exit /b 1
"%TVK_RELAY_BUILD_DIR%\venv\Scripts\python.exe" packages.py --platform windows-x64 --binary "%TVK_RELAY_BUILD_DIR%\dist\tvk-relay.exe" --release-dir "%TVK_RELAY_RELEASES%"
if errorlevel 1 exit /b 1
echo Build output: %TVK_RELAY_BUILD_DIR%\dist\tvk-relay.exe
echo Release archive: %TVK_RELAY_RELEASES%\tvk-relay-windows-x64.zip
