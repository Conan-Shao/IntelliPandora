#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
The chromedriver for the emulator's WebView, for the CI acceptance of H5 in
an app (test_webview_on_emulator.py): the version pinned here for the
WebView's major version, downloaded from Chrome for Testing and checked
against its pinned sha256 before it is unpacked. Nothing else is fetched,
and a WebView whose major version is not pinned fails the job, naming the
version to pin: the system image is Google's and can move.

    python test/testandroid/chromedriver.py 'com.google.android.webview 113.0.5672.136' build/chromedriver

The first argument is what `adb shell dumpsys webviewupdate` names as the
current WebView package; the second where the driver goes. Prints its path.
"""
import hashlib
import io
import os
import re
import stat
import sys
import urllib.request
import zipfile

PINNED = {
    # major: (chromedriver version, sha256 of the linux64 zip)
    113: ('113.0.5672.63', '126151e17b5e42a39d6945f1df2b675d08ad2c79b469a84ecca3aa32f9b9a127'),
}
"""chromedriver for each WebView major version CI has met. A new one: the version from
`latest-versions-per-milestone.json` of Chrome for Testing (before 115, LATEST_RELEASE_<major> of the
old site), and the zip's sha256 computed once and checked against the storage's own MD5 (x-goog-hash).
113: the android-34 google_apis image's WebView 113.0.5672.136 (2026-12-01)."""

CFT = 'https://storage.googleapis.com/chrome-for-testing-public/{v}/linux64/chromedriver-linux64.zip'
LEGACY = 'https://chromedriver.storage.googleapis.com/{v}/chromedriver_linux64.zip'
"""Chrome for Testing has chromedriver from 115 on; before that, the old download site."""

VERSION = re.compile(r'(\d+)\.\d+\.\d+\.\d+')


def major(webview: str) -> int:
    """The major version in `adb shell dumpsys webviewupdate`'s current package line."""
    _m = VERSION.search(webview or '')
    if not _m:
        raise SystemExit('chromedriver: no WebView version in {!r}'.format(webview))
    return int(_m.group(1))


def url(version: str) -> str:
    return (CFT if int(version.split('.')[0]) >= 115 else LEGACY).format(v=version)


def fetch(address: str) -> bytes:
    # bandit B310: a fixed https address on Google's storage, built from a pinned version
    with urllib.request.urlopen(address, timeout=120) as _r:  # nosec B310
        return _r.read()


def unpack(data: bytes, sha256: str, dest: str) -> str:
    """The chromedriver binary from the zip `data`, written to `dest` -- only if the zip's sha256 is `sha256`."""
    _got = hashlib.sha256(data).hexdigest()
    if _got != sha256:
        raise SystemExit('chromedriver: sha256 {} is not the pinned {}'.format(_got, sha256))
    with zipfile.ZipFile(io.BytesIO(data)) as _z:
        _names = [_n for _n in _z.namelist() if os.path.basename(_n) == 'chromedriver']
        if len(_names) != 1:
            raise SystemExit('chromedriver: the zip holds {} chromedriver files'.format(len(_names)))
        _binary = _z.read(_names[0])
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    with open(dest, 'wb') as _f:
        _f.write(_binary)
    os.chmod(dest, os.stat(dest).st_mode | stat.S_IXUSR)
    return os.path.abspath(dest)


def main(argv) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    _major = major(argv[0])
    if _major not in PINNED:
        raise SystemExit('chromedriver: the emulator\'s WebView is {} (major {}); pin a chromedriver for it in '
                         'test/testandroid/chromedriver.py'.format(argv[0], _major))
    _version, _sha256 = PINNED[_major]
    print(unpack(fetch(url(_version)), _sha256, argv[1]))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
