# -*- coding: utf-8 -*-
"""
@File  : test_session_fixtures.py
@Time  : 2026-12-27

The fixtures the framework's plugins define for a whole session, with every
warning an error (decision 35 §A6). pytest 9.2 warns of one that is a method of
the plugin's instance, and pytest 10 refuses it: a project whose pytest.ini
says `filterwarnings = error` had every Web, Android and iOS case fail.
"""
import subprocess
import sys

CONFTEST = '''
import sys, types
import pytest
from ipandora.core import android, ios, web

sys.modules['uiautomator2'] = types.SimpleNamespace(connect=lambda serial: 'the device')
_appium = types.ModuleType('appium')
_appium.webdriver = types.SimpleNamespace(Remote=lambda server, options: types.SimpleNamespace(quit=lambda: None))
sys.modules['appium'] = _appium
ios.options = lambda settings, root: None


class Playwright:
    """Defines browser_context_args first, as pytest-playwright does."""

    @pytest.fixture(scope='session')
    @classmethod
    def browser_context_args(cls):
        return {'locale': 'zh-CN'}


def pytest_configure(config):
    for _plugin in (Playwright(), web.ContextDefaults(), android.Fixtures(), ios.Fixtures()):
        config.pluginmanager.register(_plugin)
'''

CASE = '''
from ipandora.core.schedule.runtime import Runtime

Runtime.Web.viewport = {'width': 800, 'height': 600}


class TestIt:
    def test_each(self, browser_context_args, android_device, ios_driver):
        assert browser_context_args == {'locale': 'zh-CN', 'viewport': {'width': 800, 'height': 600}}
        assert android_device == 'the device' and ios_driver.quit
'''


def test_none_is_bound_to_an_instance(tmp_path):
    (tmp_path / 'conftest.py').write_text(CONFTEST, encoding='utf-8')
    (tmp_path / 'test_it.py').write_text(CASE, encoding='utf-8')
    (tmp_path / 'pytest.ini').write_text('[pytest]\nfilterwarnings = error\n', encoding='utf-8')
    _r = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-p', 'no:playwright', str(tmp_path)],
                        cwd=str(tmp_path), capture_output=True, text=True, timeout=120)
    assert _r.returncode == 0 and '1 passed' in _r.stdout, _r.stdout[-3000:] + _r.stderr[-1000:]
