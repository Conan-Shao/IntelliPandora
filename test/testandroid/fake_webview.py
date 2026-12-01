# -*- coding: utf-8 -*-
"""
A stand-in for a chromedriver session on an app's WebView: core/android.py's
WebView class -- Selenium's own Chrome driver -- with only `execute`, what
goes to chromedriver, answered here. find_element, find_elements,
page_source, get_log and quit are Selenium's real code, and so is what the
WebView class adds to them.
"""
from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.remote.command import Command
from selenium.webdriver.remote.locator_converter import LocatorConverter
from selenium.webdriver.remote.webelement import WebElement

from ipandora.core import android

PAGE_HTML = '''<!doctype html>
<html><head><title>Cart</title></head>
<body>
  <h1 id="cart-title">Your cart</h1>
  <button id="pay-now" data-testid="pay" aria-label="Pay">Pay now</button>
  <a href="/checkout">Checkout</a>
  <input name="coupon" placeholder="Coupon code">
</body></html>'''

BROWSER_LOG = [
    {'level': 'INFO', 'message': 'http://127.0.0.1:8000/cart 10:2 "cart loaded"', 'source': 'console-api',
     'timestamp': 1},
    {'level': 'SEVERE', 'message': 'http://127.0.0.1:8000/cart 42:7 Uncaught TypeError: price is undefined '
                                   'token=abc123secret', 'source': 'javascript', 'timestamp': 2},
]


class _Executor:
    def __init__(self, calls):
        self.calls = calls

    def close(self):
        self.calls.append(('closed',))


VIEWS = []
"""Every stand-in made, in order."""


def webview(options=None, present=('[id="cart-title"]',), html=PAGE_HTML, log=None):
    """A stand-in attached with `options`; elements whose (converted) locator value is in `present` are found."""
    _class = android.webview_class()

    class FakeWebView(_class):
        def __init__(self):
            # no super().__init__(): it would start chromedriver
            self.locator_converter = LocatorConverter()
            self._web_element_cls = WebElement
            self.session_id = 'fake-webview'
            self._websocket_connection = None
            self._request = None
            self.service = None
            self.calls = []
            self.command_executor = _Executor(self.calls)
            self.options = options
            self.present = set(present)
            self.html = html
            self.log = list(BROWSER_LOG if log is None else log)
            self.broken = set()

        def stop_client(self):
            self.calls.append(('stopped',))

        def execute(self, driver_command, params=None):
            params = params or {}
            if driver_command in self.broken:
                raise RuntimeError('{} failed on the stand-in'.format(driver_command))
            if driver_command == Command.FIND_ELEMENT:
                self.calls.append(('find', params.get('using'), params.get('value')))
                if params.get('value') in self.present:
                    return {'value': WebElement(self, 'el')}
                raise NoSuchElementException('no such element: Unable to locate element')
            if driver_command == Command.FIND_ELEMENTS:
                self.calls.append(('finds', params.get('using'), params.get('value')))
                return {'value': [WebElement(self, 'el')] if params.get('value') in self.present else []}
            if driver_command == Command.GET_PAGE_SOURCE:
                return {'value': self.html}
            if driver_command == Command.GET_LOG:
                if params.get('type') != 'browser':
                    raise RuntimeError('log type {!r} is not the page console'.format(params.get('type')))
                # chromedriver hands each entry out once
                _entries, self.log = self.log, []
                return {'value': _entries}
            if driver_command == Command.QUIT:
                self.calls.append(('quit',))
                return {'value': None}
            self.calls.append((driver_command, params))
            return {'value': None}

    _view = FakeWebView()
    VIEWS.append(_view)
    return _view
