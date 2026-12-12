# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : browser_world.py
@Time  : 2026-12-12

A world for a browser agent (docs/design/decisions/29 §3.7): a web page the
agent works through tools, and an end state read off the page -- so the
standard grader judges a browser agent as it judges any other, by what the
system became, not by what the agent said.

    from ipandora.core.eval.browser_world import BrowserWorld

    def world(task):
        return BrowserWorld('http://127.0.0.1:8000/shop.html',
                            read={'cart': '#cart-count', 'where': ':url'},
                            storage=['cart'], requests=['**/api/orders'])

    expected:
      state:
        changes:
          read.cart: '1'
          requests: [{method: POST, path: /api/orders, body: {sku: A1, qty: 1}}]

What the snapshot holds is only what the spec names, because everything in
it must stay as it was unless the task says otherwise:

- read: name -> a CSS selector: the text of the first match, or the value
  of an input, a textarea or a select; None when nothing matches. `:url`
  and `:title` read the page's address (path and query) and title.
- cookies: the cookies to watch, recorded as whether each is set (True or
  False), never by value -- a session cookie is a credential, and a new one
  every run, so its value could be neither published nor expected. The
  value of a cookie that is a setting (a language, a currency) is recorded
  when it is named in cookie_values.
- storage: the localStorage keys to watch.
- requests: glob patterns of URLs; each request to one is recorded with its
  method, path and query, and body (JSON or a form, parsed) -- so a task can
  say that an order was sent, or that nothing was.

Tools (tools(), with their JSON Schemas): goto, click, fill, press, select,
read. goto stays on http(s) -- a page the agent opens is read back into the
transcript, so file:///etc/... would publish the machine's files -- except
under the start page's own directory when the start page is a local file.
An agent's own mistake -- a selector that matches nothing, a page that
times out -- is the tool's answer, {'ok': False, 'error': ...}, as a browser
tool hands it to a model; it is never raised, so it is never taken for the
infrastructure failing.

Each world is a fresh browser context. By default a world launches its own
browser, so trials on several threads do not share one (Playwright's
objects belong to the thread that made them); pass `browser=` to reuse one
when trials run one at a time. close() ends it; standard.converse() and the
reference's replay close the worlds they make. Needs the `web` extra.
"""
import fnmatch
import json
import posixpath
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

TEXT_LIMIT = 4000
"""Characters read() hands back: a whole page of text is not an observation."""

SPECIAL = {':url', ':title'}

_SELECTOR = {'type': 'string', 'minLength': 1}


def _args(**props) -> Dict[str, Any]:
    _required = [_k for _k in props if not _k.startswith('_')]
    return {'type': 'object', 'properties': {_k.lstrip('_'): _v for _k, _v in props.items()},
            'required': _required, 'additionalProperties': False}


TOOLS = {
    'goto': _args(url={'type': 'string', 'minLength': 1}),
    'click': _args(selector=_SELECTOR),
    'fill': _args(selector=_SELECTOR, text={'type': 'string'}),
    'press': _args(selector=_SELECTOR, key={'type': 'string', 'minLength': 1}),
    'select': _args(selector=_SELECTOR, value={'type': 'string'}),
    'read': _args(_selector=_SELECTOR),
}
"""The tools and their arguments as JSON Schema (read's selector is optional: the whole page)."""


def _path(url: str) -> str:
    _u = urlsplit(url)
    return _u.path + ('?' + _u.query if _u.query else '')


def _body(request) -> Any:
    _text = request.post_data
    if not _text:
        return None
    _type = (request.headers or {}).get('content-type', '')
    try:
        if 'json' in _type:
            return json.loads(_text)
        if 'x-www-form-urlencoded' in _type:
            return dict(parse_qsl(_text, keep_blank_values=True))
    except ValueError:
        pass
    return _text


def _may_open(url: str, start: str) -> bool:
    _u = urlsplit(url)
    if _u.scheme in ('http', 'https'):
        return True
    _s = urlsplit(start)
    if _u.scheme == 'file' and _s.scheme == 'file':
        _home = posixpath.dirname(_s.path) + '/'
        return posixpath.normpath(unquote(_u.path)).startswith(posixpath.normpath(unquote(_home)) + '/')
    return False


class BrowserWorld:

    def __init__(self, start: str, read: Optional[Dict[str, str]] = None, cookies: Sequence[str] = (),
                 cookie_values: Sequence[str] = (), storage: Sequence[str] = (), requests: Sequence[str] = (), browser=None,
                 timeout: float = 5000, launch: Optional[Dict[str, Any]] = None):
        if not isinstance(start, str) or not start:
            raise ValueError('start is the address the agent begins at')
        for _name, _sel in (read or {}).items():
            if not isinstance(_sel, str) or not _sel:
                raise ValueError('read: {!r} needs a CSS selector, :url or :title'.format(_name))
        self.start = start
        self._read = dict(read or {})
        _both = sorted(set(cookies) & set(cookie_values))
        if _both:
            raise ValueError('cookies and cookie_values both name {}: a cookie is watched one way'.format(_both))
        self._cookies, self._values, self._storage = list(cookies), list(cookie_values), list(storage)
        self._patterns = list(requests)
        self._timeout = timeout
        self._requests: List[Dict[str, Any]] = []
        self._own = None
        self._browser = browser
        self._context = None
        # A start page that does not load raised out of here with the browser,
        # and the Playwright driver this world had started, still running: no
        # world was returned, so nothing closed them, and every later world on
        # that thread failed with "using Playwright Sync API inside the
        # asyncio loop". Whatever was opened is closed before the error goes on.
        try:
            if browser is None:
                from playwright.sync_api import sync_playwright
                self._own = sync_playwright().start()
                self._browser = self._own.chromium.launch(**(launch or {}))
            self._context = self._browser.new_context()
            self.page = self._context.new_page()
            self.page.set_default_timeout(timeout)
            self.page.on('request', self._record)
            self.page.goto(start)
        except BaseException:
            self.close()
            raise

    # -- what the agent can do --------------------------------------------------------------

    def tools(self) -> Dict[str, Any]:
        return json.loads(json.dumps(TOOLS))

    def call(self, name: str, **args) -> Any:
        """Run a tool. The agent's mistakes come back as {'ok': False, 'error': ...}."""
        from playwright.sync_api import Error as PlaywrightError
        _tool = getattr(self, '_tool_' + name, None) if name in TOOLS else None
        if _tool is None:
            return {'ok': False, 'error': 'no such tool: {} (tools: {})'.format(name, ', '.join(TOOLS))}
        try:
            return _tool(**args)
        except TypeError as exc:
            return {'ok': False, 'error': 'arguments: {}'.format(exc)}
        except PlaywrightError as exc:
            return {'ok': False, 'error': str(exc).strip().splitlines()[0][:300]}

    def _tool_goto(self, url):
        _to = urljoin(self.page.url or self.start, url)
        if not _may_open(_to, self.start):
            return {'ok': False, 'error': 'goto opens http(s) pages only: {}'.format(_to[:200])}
        self.page.goto(_to)
        return {'ok': True, 'url': _path(self.page.url), 'title': self.page.title()}

    def _tool_click(self, selector):
        self.page.click(selector)
        return {'ok': True, 'url': _path(self.page.url)}

    def _tool_fill(self, selector, text):
        self.page.fill(selector, text)
        return {'ok': True}

    def _tool_press(self, selector, key):
        self.page.press(selector, key)
        return {'ok': True, 'url': _path(self.page.url)}

    def _tool_select(self, selector, value):
        self.page.select_option(selector, value)
        return {'ok': True}

    def _tool_read(self, selector='body'):
        _text = self.page.inner_text(selector)
        _cut = len(_text) > TEXT_LIMIT
        return {'ok': True, 'text': _text[:TEXT_LIMIT] + ('…（共 {} 字）'.format(len(_text)) if _cut else '')}

    # -- what the grader reads ------------------------------------------------------------------

    def _record(self, request) -> None:
        if any(fnmatch.fnmatch(request.url, _p) for _p in self._patterns):
            self._requests.append({'method': request.method, 'path': _path(request.url), 'body': _body(request)})

    def _value(self, selector: str) -> Optional[str]:
        if selector == ':url':
            return _path(self.page.url)
        if selector == ':title':
            return self.page.title()
        _el = self.page.locator(selector).first
        if not _el.count():
            return None
        if _el.evaluate('e => ["INPUT", "TEXTAREA", "SELECT"].includes(e.tagName)'):
            return _el.input_value()
        return _el.inner_text().strip()

    def snapshot(self) -> Dict[str, Any]:
        _out: Dict[str, Any] = {'read': {_n: self._value(_s) for _n, _s in self._read.items()}}
        if self._cookies or self._values:
            _jar = {_c['name']: _c['value'] for _c in self._context.cookies()}
            _out['cookies'] = {_n: _n in _jar for _n in self._cookies}
            _out['cookies'].update({_n: _jar.get(_n) for _n in self._values})
        if self._storage:
            _all = self.page.evaluate('() => Object.fromEntries(Object.entries(window.localStorage))')
            _out['storage'] = {_k: _all.get(_k) for _k in self._storage}
        if self._patterns:
            _out['requests'] = [dict(_r) for _r in self._requests]
        return _out

    def close(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
                self._context = None
        finally:
            if self._own is not None:
                try:
                    if self._browser is not None:
                        self._browser.close()
                finally:
                    self._own.stop()
                    self._own = None


__all__ = ['BrowserWorld', 'TOOLS', 'TEXT_LIMIT']
