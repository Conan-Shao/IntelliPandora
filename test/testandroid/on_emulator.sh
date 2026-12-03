#!/usr/bin/env bash
# The Android acceptance on CI's emulator (.github/workflows/ci.yml, job
# `android`): the native app (the system Settings app), then H5 in an app --
# a WebView app built here from the SDK's tools (test/testandroid/webview_app)
# -- through the chromedriver pinned for the image's WebView version
# (test/testandroid/chromedriver.py). And App performance on Settings
# (core/perf.py, docs/design/decisions/20 phase 1).
set -euo pipefail

pytest test/testandroid/test_on_emulator.py -v
pytest test/testandroid/test_perf_on_emulator.py -v

webview=$(adb shell dumpsys webviewupdate | tr -d '\r' \
  | sed -n 's/.*Current WebView package (name, version): (\(.*\))/\1/p' | head -n 1)
echo "WebView: ${webview:-not found}"
bash test/testandroid/webview_app/build.sh build/webview-app.apk
adb install -r build/webview-app.apk
CHROMEDRIVER=$(python test/testandroid/chromedriver.py "$webview" build/chromedriver/chromedriver)
export CHROMEDRIVER
pytest test/testandroid/test_webview_on_emulator.py -v
