# -*- coding: utf-8 -*-
"""
@File  : test_web_perf_run.py
@Time  : 2026-12-05

Web performance through run(): the report's table, and --update-baseline
accepting a browser's series. Its own module: run() starts pytest-playwright
in this process, which cannot share it with the Playwright that
test_web_perf.py keeps open for its module.
"""
import textwrap

import pytest

from ipandora.core import perf
from ipandora.core.report import build
from ipandora.core.report.render import to_html
from ipandora.core.runner import run
from test.testweb.test_web_perf import isolated, site  # noqa: F401 -- fixtures

pytest.importorskip('playwright', reason='web tests need the `web` extra')
pytest.importorskip('pytest_playwright', reason='web tests need the `web` extra')


class TestInTheRun:
    """Through run(): the report's table, and --update-baseline accepting a browser's series."""

    def suite(self, tmp_path, site):
        _dir = tmp_path / 'suite'
        _dir.mkdir(exist_ok=True)
        (_dir / 'test_shop.py').write_text(textwrap.dedent('''
            from ipandora.core import perf
            from ipandora.core.assertion import assert_all

            def test_home(page):
                home = perf.page_load(page, {url!r}, runs=4)
                assert_all(home.cls.at_most(0.5), perf.no_regression(home.transfer))
        ''').format(url=site + '/shop.html'), encoding='utf-8')
        return str(_dir)

    def test_the_report_and_the_baseline(self, site, tmp_path):
        _suite = self.suite(tmp_path, site)
        _first = run(_suite, quiet=True, baseline='', persist=False)
        [_case] = _first.cases
        assert _case.outcome == 'passed', _case.message
        _html = to_html(build(_first))
        assert '累积布局偏移（CLS）' in _html and '浏览器性能条目的原始数据' in _html
        _cls = next(_r for _r in _case.perf if _r['key'] == 'cls')
        # the table's cell, median (lowest–highest), as a score: the number alone is in the judgement's text too
        assert '{:.3f}（{:.3f}–{:.3f}）'.format(_cls['median'], _cls['low'], _cls['high']) in _html
        # accepted: the next run judges the transfer against it
        _path = str(tmp_path / 'perf_baseline.json')
        perf.save_baseline(_path, perf.updated_baseline({}, _first))
        _kept = perf.load_baseline(_path)['devices']
        [(_signature, _cases)] = _kept.items()
        assert _signature.startswith('chromium ') and set(_cases[_case.nodeid]) >= {'lcp', 'cls', 'transfer'}
