#!/bin/bash
# Double-click me. Builds the tools, reads the real sensors, then opens the app.
cd "$(dirname "$0")" || exit 1
finish() { echo; read -r -p "Press Return to close."; exit "$1"; }

if ! xcode-select -p >/dev/null 2>&1; then
  echo "Apple's developer tools are missing. Click Install in the window that opens,"
  echo "wait for it to finish, then double-click this file again."
  xcode-select --install
  finish 1
fi

mkdir -p data
{
  date
  echo "== build"
  make 2>&1 || { echo "BUILD FAILED"; exit 1; }
  echo "== doctor"
  python3 -m telemetry doctor 2>&1 || { echo "DOCTOR FAILED"; exit 1; }
  echo "== probe (loads the CPU for about 25 seconds)"
  python3 -m telemetry probe 2>&1
} | tee data/check.txt
[ "${PIPESTATUS[0]}" -eq 0 ] || { echo "Something needs fixing. The details are in data/check.txt."; finish 1; }

echo
echo "Your real readings are above, and saved in data/check.txt."
echo "Opening the app. Type your Mac password if it asks (nothing shows as you type)."
python3 -m telemetry app
finish $?
