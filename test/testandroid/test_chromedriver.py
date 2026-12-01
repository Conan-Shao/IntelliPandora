# -*- coding: utf-8 -*-
"""
@File  : test_chromedriver.py
@Time  : 2026-12-01

test/testandroid/chromedriver.py, which fetches the chromedriver CI's
emulator acceptance runs H5 through: only a pinned version, only with its
pinned sha256. No network: the download is replaced.
"""
import hashlib
import io
import os
import zipfile

import pytest

from test.testandroid import chromedriver

DUMPSYS = 'com.google.android.webview, 133.0.6943.137'


def _zip(files) -> bytes:
    _buf = io.BytesIO()
    with zipfile.ZipFile(_buf, 'w') as _z:
        for _name, _data in files.items():
            _z.writestr(_name, _data)
    return _buf.getvalue()


ZIP = _zip({'chromedriver-linux64/chromedriver': b'\x7fELF driver', 'chromedriver-linux64/LICENSE': b'BSD'})
SHA = hashlib.sha256(ZIP).hexdigest()


class TestTheVersion:
    def test_the_major_version_of_the_current_webview(self):
        assert chromedriver.major(DUMPSYS) == 133

    @pytest.mark.parametrize('line', ['', 'com.google.android.webview', None])
    def test_no_version_stops(self, line):
        with pytest.raises(SystemExit, match='no WebView version'):
            chromedriver.major(line)

    def test_chrome_for_testing_from_115_and_the_old_site_before(self):
        assert chromedriver.url('133.0.6943.141') == (
            'https://storage.googleapis.com/chrome-for-testing-public/133.0.6943.141/linux64/chromedriver-linux64.zip')
        assert chromedriver.url('115.0.5790.102').startswith('https://storage.googleapis.com/chrome-for-testing-public/')
        assert chromedriver.url('114.0.5735.90') == (
            'https://chromedriver.storage.googleapis.com/114.0.5735.90/chromedriver_linux64.zip')


class TestOnlyThePinnedFile:
    def test_the_pinned_zip_gives_an_executable_driver(self, tmp_path):
        _path = chromedriver.unpack(ZIP, SHA, str(tmp_path / 'bin' / 'chromedriver'))
        with open(_path, 'rb') as _f:
            assert _f.read() == b'\x7fELF driver'
        assert os.access(_path, os.X_OK)

    def test_another_zip_is_refused_and_nothing_is_written(self, tmp_path):
        _other = _zip({'chromedriver-linux64/chromedriver': b'something else'})
        with pytest.raises(SystemExit, match='is not the pinned'):
            chromedriver.unpack(_other, SHA, str(tmp_path / 'chromedriver'))
        assert not (tmp_path / 'chromedriver').exists()

    @pytest.mark.parametrize('files', [{'LICENSE': b'BSD'}, {'a/chromedriver': b'1', 'b/chromedriver': b'2'}])
    def test_a_zip_without_exactly_one_driver_is_refused(self, tmp_path, files):
        _data = _zip(files)
        with pytest.raises(SystemExit, match='chromedriver files'):
            chromedriver.unpack(_data, hashlib.sha256(_data).hexdigest(), str(tmp_path / 'chromedriver'))


class TestMain:
    def test_an_unpinned_webview_fails_naming_it(self, monkeypatch, tmp_path):
        monkeypatch.setattr(chromedriver, 'PINNED', {})
        monkeypatch.setattr(chromedriver, 'fetch', lambda _url: pytest.fail('fetched an unpinned driver'))
        with pytest.raises(SystemExit, match=r'133\.0\.6943\.137 \(major 133\); pin'):
            chromedriver.main([DUMPSYS, str(tmp_path / 'chromedriver')])

    def test_a_pinned_webview_fetches_its_version(self, monkeypatch, tmp_path, capsys):
        _fetched = []
        monkeypatch.setattr(chromedriver, 'PINNED', {133: ('133.0.6943.141', SHA)})
        monkeypatch.setattr(chromedriver, 'fetch', lambda _url: _fetched.append(_url) or ZIP)
        assert chromedriver.main([DUMPSYS, str(tmp_path / 'chromedriver')]) == 0
        assert _fetched == [chromedriver.url('133.0.6943.141')]
        assert capsys.readouterr().out.strip() == str(tmp_path / 'chromedriver')

    def test_every_pin_is_a_version_and_a_sha256(self):
        for _major, (_version, _sha) in chromedriver.PINNED.items():
            assert _version.split('.')[0] == str(_major)
            assert len(_sha) == 64 and int(_sha, 16) >= 0

    def test_wrong_arguments_print_the_usage(self, capsys):
        assert chromedriver.main([]) == 2
        assert 'chromedriver.py' in capsys.readouterr().err
