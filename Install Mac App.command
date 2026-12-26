#!/bin/bash
# Builds Thermal Checkup.app, puts it in your Applications folder and opens it.
cd "$(dirname "$0")" || exit 1
mkdir -p data
exec > >(tee data/install.txt) 2>&1
fail() { echo; echo "NOT INSTALLED: $1"; sleep 0.3; exit 1; }

if ! xcode-select -p >/dev/null 2>&1; then
  xcode-select --install
  fail "Apple's developer tools are missing. Click Install in the window that opened, wait, then run this again."
fi
date; sw_vers
echo "Building..."
make || fail "the tools did not build."

NAME="Thermal Checkup"
APP="build/$NAME.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/backend"
c++ -std=c++17 -O2 -fobjc-arc macos/ThermalCheckup.mm -o "$APP/Contents/MacOS/ThermalCheckup" \
  -framework Cocoa -framework QuartzCore -framework WebKit -framework UniformTypeIdentifiers || fail "the app did not build."
cp macos/AppIcon.icns "$APP/Contents/Resources/"
cp -R telemetry thermal ui bin "$APP/Contents/Resources/backend/"
find "$APP" -name __pycache__ -prune -exec rm -rf {} +
cp macos/Info.plist "$APP/Contents/Info.plist"
/usr/bin/plutil -replace TCDataFolder -string "$PWD/data" "$APP/Contents/Info.plist" || fail "Info.plist"
codesign --force --deep --sign - "$APP" || fail "the app could not be signed."

pgrep -x ThermalCheckup >/dev/null && osascript -e "tell application id \"app.thermalcheckup.mac\" to quit" >/dev/null 2>&1
for _ in $(seq 40); do pgrep -x ThermalCheckup >/dev/null || break; sleep 0.25; done   # opening it again too soon does nothing
mkdir -p "$HOME/Applications"
rm -rf "$HOME/Applications/$NAME.app"
ditto "$APP" "$HOME/Applications/$NAME.app" || fail "the app could not be copied."
open "$HOME/Applications/$NAME.app" || fail "the app did not open."
echo
echo "INSTALLED. $NAME is open, and it is in the Applications folder inside your home folder."
echo "You can close this window."
sleep 0.3
