#!/usr/bin/env bash
# The Android acceptance on CI's emulator (.github/workflows/ci.yml, job
# `android`): the native app (the system Settings app), then H5 in an app
# (the system image's WebView Shell) through the chromedriver pinned for the
# image's WebView version (test/testandroid/chromedriver.py).
set -euo pipefail

pytest test/testandroid/test_on_emulator.py -v

webview=$(adb shell dumpsys webviewupdate | tr -d '\r' \
  | sed -n 's/.*Current WebView package (name, version): (\(.*\))/\1/p' | head -n 1)
echo "WebView: ${webview:-not found}"
if ! adb shell pm list packages org.chromium.webview_shell | grep -q webview_shell; then
  echo "::error::the system image has no WebView Shell (org.chromium.webview_shell)"
  exit 1
fi
CHROMEDRIVER=$(python test/testandroid/chromedriver.py "$webview" build/chromedriver/chromedriver)
export CHROMEDRIVER
pytest test/testandroid/test_webview_on_emulator.py -v
