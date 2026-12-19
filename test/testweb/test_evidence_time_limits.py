# -*- coding: utf-8 -*-
"""
@File  : test_evidence_time_limits.py
@Time  : 2026-12-19

The failure evidence of a web page asks nothing without a time limit
(decision 34 §A2). A stand-in page, no browser: it answers only what is
asked with a time limit and raises on everything else.
"""
import pytest

from ipandora.core import web


class TestEveryCallHasATimeLimit:
    """
    Decision 34 §A2: the whole of the failure evidence of a page, against a page that answers only what is
    asked with a time limit. Everything Playwright does without one -- page.evaluate(), title(), content(),
    screenshot() -- waits for ever on a page a dialog blocks. test_page_snapshot.py lists the two calls
    the snapshot made; CR80's page.evaluate() was a third, in another function, and nothing noticed it.
    """

    @staticmethod
    def _strict_page(url, body):
        """
        (page, calls): a stand-in that answers only calls given a time limit. Anything else asked of it --
        any attribute it does not list, so a call added later is caught too -- is recorded and raises.
        """
        _calls = []

        class _Strict:
            def __getattr__(self, name):
                _calls.append(('{}.{}'.format(type(self).__name__, name), 'untimed'))
                raise AssertionError('{}.{} asked: not a call with a time limit'.format(type(self).__name__, name))

        class Locator(_Strict):
            def evaluate(self, expression, arg=None, timeout=None):
                _calls.append(('Locator.evaluate', timeout))
                if timeout is None:
                    raise AssertionError('Locator.evaluate() asked with no time limit')
                if 'innerHTML' in expression:                   # is the page empty?
                    return bool(body)
                return {'title': 'T', 'secrets': []}

            def aria_snapshot(self, timeout=None):
                _calls.append(('Locator.aria_snapshot', timeout))
                if timeout is None:
                    raise AssertionError('Locator.aria_snapshot() asked with no time limit')
                return body

        class Frame(_Strict):
            def __init__(self):
                self.url = url

            def locator(self, selector):
                return Locator()

        class Page(_Strict):
            def __init__(self):
                self.url = url
                self.main_frame = Frame()
                self.frames = [self.main_frame]

            def is_closed(self):
                return False

            def locator(self, selector):
                return Locator()
        Page.__module__ = 'playwright.sync_api._generated'
        return Page(), _calls

    @pytest.mark.parametrize('url, body, kept', [
        ('http://x/a', '- heading "Pay" [level=1]', True),
        ('about:blank', '- heading "Filled in place" [level=1]', True),      # CR80
        ('about:blank', '', False),
    ])
    def test_the_evidence_of_a_page(self, url, body, kept, tmp_path, monkeypatch):
        from ipandora.core.assertion.visual import ARTIFACTS_VAR
        monkeypatch.setenv(ARTIFACTS_VAR, str(tmp_path))
        _page, _calls = self._strict_page(url, body)
        _kept = web.keep_evidence('t::a', {'page': _page})
        assert [_c for _c in _calls if _c[1] in ('untimed', None)] == [], _calls
        assert all(_t == web.SNAPSHOT_TIMEOUT for _, _t in _calls), _calls
        assert bool(_kept) is kept and (not kept or body in _kept[0]['text'])
