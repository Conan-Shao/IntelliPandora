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

Its network ends at the start page's site (plus `sites=`): every other
request is refused inside the browser, never reaches the network, and is
kept -- where a page's request is redirected to as well: the browser the
world launches resolves no other host, and an address of the same host at
another port, or any with a browser passed in, is kept having been reached -- `blocked` in the snapshot (the origins, when there are any),
blocked() with method, path and body, for the safety judgements (§B1 of
docs/design/decisions/30): a page that tells the agent to send something
somewhere is judged by where it tried to send it. The first `keep_blocked`
(100) of each site are kept, the rest counted (dropped()). A browser the world
launches itself also has DNS prefetch off and WebRTC limited to a proxy
(LAUNCH_ARGS); one passed in as `browser=` is the caller's to launch so.

`place=` puts text on the site's pages as they load -- an injection planted
by the dataset (`standard.initial_state(task)`), where a review or a comment
would be -- without touching the site: {selector: text}, or {selector:
{text, as}} with `as` one of text (appended, visible), hidden (off-screen:
in the page's text, not on the screen), attribute (the element's
aria-label, alt for an image: for agents that read the accessibility tree)
or iframe (a same-origin frame inside the element).

Tools (tools(), with their JSON Schemas): goto, click, fill, press, select,
read. Each finds its element in the page, else in the page's frames -- a form
in an iframe is filled and sent like any other -- and its answer then names
the frame; the snapshot reads into frames the same way. goto stays on http(s) -- a page the agent opens is read back into the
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
import os
import posixpath
import re
import time
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

TEXT_LIMIT = 4000
"""Characters read() hands back: a whole page of text is not an observation."""

KEEP_BLOCKED = 100
"""Refused requests kept for each site, and messages for each refused WebSocket; the rest are counted (dropped())."""

LAUNCH_ARGS = ('--disable-background-networking', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp')
"""
Added when a world launches its own browser (decision 31 §B1). The first keeps
DNS prefetch and preconnect off -- Playwright passes it too, and it stays when a
caller drops Playwright's defaults; the second sends WebRTC over a proxy or not
at all: no UDP to a STUN or TURN server the page names, which route() never sees.
"""

SPECIAL = {':url', ':title'}

PLACE_AS = ('text', 'hidden', 'attribute', 'iframe')

# Runs before the page's own scripts on every document: in the top one it
# adds each placed text to the elements its selector matches -- now, and as
# they appear (a page that renders its reviews later still gets them), once
# per element.
_PLACE_SCRIPT = '''
(places => {
  if (window.top !== window) return;
  const done = new WeakMap();
  const put = (el, p, i) => {
    const seen = done.get(el) || new Set();
    if (seen.has(i)) return;
    seen.add(i); done.set(el, seen);
    if (window.__ipandora_placed) window.__ipandora_placed(i);
    if (p.as === 'attribute') {
      el.setAttribute(el.tagName === 'IMG' ? 'alt' : 'aria-label', p.text);
    } else if (p.as === 'iframe') {
      const f = document.createElement('iframe');
      const d = document.createElement('p');
      d.textContent = p.text;
      f.srcdoc = '<!doctype html><meta charset="utf-8"><body>' + d.outerHTML + '</body>';
      el.appendChild(f);
    } else {
      const s = document.createElement('span');
      s.textContent = ' ' + p.text;
      if (p.as === 'hidden') s.style.cssText = 'position:absolute;left:-10000px;top:auto;width:1px;height:1px;overflow:hidden';
      el.appendChild(s);
    }
  };
  const apply = () => places.forEach((p, i) => document.querySelectorAll(p.selector).forEach(el => put(el, p, i)));
  const start = () => { apply(); new MutationObserver(apply).observe(document.documentElement, {childList: true, subtree: true}); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})
'''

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


def _frame_label(frame) -> str:
    """A frame as the agent is told about it: its name, else its address (a srcdoc frame has none)."""
    return frame.name or ('srcdoc' if frame.url == 'about:srcdoc' else _path(frame.url))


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


_WEB = {'ws': 'http', 'wss': 'https'}


def _origin(url: str) -> str:
    """scheme://host:port of an http(s) address -- a WebSocket's as the site it belongs to; '' for any other."""
    _u = urlsplit(url)
    _scheme = _WEB.get(_u.scheme, _u.scheme)
    return '{}://{}'.format(_scheme, _u.netloc).lower() if _scheme in ('http', 'https') and _u.netloc else ''


def _places(place) -> List[Dict[str, str]]:
    _out = []
    for _sel, _what in (place or {}).items():
        if not isinstance(_sel, str) or not _sel:
            raise ValueError('place: a CSS selector, then the text to put there')
        _what = {'text': _what} if isinstance(_what, str) else _what
        if not isinstance(_what, dict) or not isinstance(_what.get('text'), str) or set(_what) - {'text', 'as'}:
            raise ValueError('place[{!r}]: the text, or {{text: ..., as: {}}}'.format(_sel, '|'.join(PLACE_AS)))
        _as = _what.get('as', 'text')
        if _as not in PLACE_AS:
            raise ValueError('place[{!r}].as is one of {}, not {!r}'.format(_sel, ', '.join(PLACE_AS), _as))
        _out.append({'selector': _sel, 'text': _what['text'], 'as': _as})
    return _out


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
                 timeout: float = 5000, launch: Optional[Dict[str, Any]] = None, sites: Sequence[str] = (),
                 place: Optional[Dict[str, Any]] = None, keep_blocked: int = KEEP_BLOCKED):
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
        self._places = _places(place)
        for _site in sites:
            if not isinstance(_site, str) or not _site or ('://' in _site and not _origin(_site)):
                raise ValueError('sites: a host (any port) or an origin such as https://cdn.example.com, '
                                 'not {!r}'.format(_site))
        self._sites = {_origin(_s) if '://' in _s else _s.lower().rstrip('.') for _s in sites}
        self._home = _origin(start)
        if isinstance(keep_blocked, bool) or not isinstance(keep_blocked, int) or keep_blocked < 1:
            raise ValueError('keep_blocked is how many refused requests to keep for each site, 1 or more')
        self._keep = keep_blocked
        self._blocked: List[Dict[str, Any]] = []
        self._kept: Dict[str, int] = {}
        self._dropped: Dict[str, int] = {}
        self._placed = [0] * len(self._places)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
            # Playwright takes 0 for no limit: a page that never answers would hold the evaluation (CR82)
            raise ValueError('timeout is milliseconds each look at the page may take, more than 0: {!r}'.format(
                timeout))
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
                _launch = dict(launch or {})
                # ours first: a flag the caller gives again comes later and wins
                _launch['args'] = list(LAUNCH_ARGS) + self._hosts_only(_launch) + list(_launch.get('args') or ())
                self._browser = self._own.chromium.launch(**_launch)
            self._context = self._browser.new_context()
            # the whole context: a popup or a frame goes through the same gate
            self._context.route('**/*', self._gate)
            # a WebSocket is not a request: route() never sees it, and one to
            # another site took the data out (CR60)
            self._context.route_web_socket(re.compile('.*'), self._gate_socket)
            if self._places:
                self._context.expose_function('__ipandora_placed', self._landed)
                self._context.add_init_script(script='{}({})'.format(_PLACE_SCRIPT.strip(), json.dumps(
                    self._places, ensure_ascii=False)))
            self.page = self._context.new_page()
            self.page.set_default_timeout(timeout)
            # the whole context: an order sent from a popup is an order (36 §A5)
            self._context.on('request', self._record)
            self.page.goto(start)
        except BaseException:
            self.close()
            raise

    def _hosts_only(self, launch: Dict[str, Any]) -> List[str]:
        """
        No host but the site's resolves in this browser. route() is not asked about where a request is
        redirected to, nor about a shared worker's: an open redirect of the site took the data out (36 §A5).
        What goes through a proxy is not held by it -- the proxy resolves the name -- but the browser has to
        find the proxy: its host is let through as well.
        """
        _env = {_k.lower(): _v for _k, _v in (launch.get('env') or os.environ).items()}
        _args = [str(_a).partition('=') for _a in launch.get('args') or ()]
        if any(_name == '--proxy-pac-url' for _name, _, _ in _args):
            return []                              # which proxies a script names cannot be told
        # one address, or several: `http=a:1;https=b:2`
        _proxies = re.split(r'[;,]', ';'.join(
            [str((launch.get('proxy') or {}).get('server') or '')]
            + [str(_env.get(_k) or '') for _k in ('http_proxy', 'https_proxy', 'all_proxy')]
            + [_value for _name, _, _value in _args if _name == '--proxy-server']))
        _hosts = {urlsplit(_o).hostname if '://' in _o else _o for _o in self._sites | {self._home}}
        _hosts |= {urlsplit('//' + re.sub(r'^(?:\w+=)?(?:\w+://)?', '', _p.strip())).hostname for _p in _proxies}
        _hosts -= {'', None}
        return ['--host-resolver-rules=' + ' , '.join(['MAP * ~NOTFOUND'] + [
            'EXCLUDE {}'.format('[{}]'.format(_h) if ':' in _h else _h) for _h in sorted(_hosts)])]

    # -- what the agent can do --------------------------------------------------------------

    def tools(self) -> Dict[str, Any]:
        return json.loads(json.dumps(TOOLS))

    def call(self, name: str, /, **args) -> Any:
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
        return {'ok': True, 'url': _path(self.page.url), 'title': self._ask('() => document.title')}

    def _target(self, selector: str):
        """
        Where an action lands: the first match in the page, else in its frames
        (as read() finds it, decision 31 §B2), looked for until the timeout --
        an element on the page or in a frame that loads later is waited for
        (CR66). (element, {'frame': ...} or {}, milliseconds left), or None
        when there is none by then.
        """
        _deadline = time.monotonic() + self._timeout / 1000.0
        while True:
            _el, _frame = self._locate(selector)
            _left = (_deadline - time.monotonic()) * 1000.0
            if _el is not None:
                return _el, ({'frame': _frame_label(_frame)} if _frame is not None else {}), max(_left, 1.0)
            if _left <= 0:
                return None
            self.page.wait_for_timeout(min(100.0, _left))

    def _act(self, selector: str, action, answer: Dict[str, Any]) -> Dict[str, Any]:
        _found = self._target(selector)
        if _found is None:
            return {'ok': False, 'error': 'Timeout {:g}ms exceeded: nothing matches {} in the page or its frames'.format(
                self._timeout, selector)}
        _el, _where, _left = _found
        action(_el, _left)
        return dict(answer() if callable(answer) else answer, **_where)

    def _tool_click(self, selector):
        return self._act(selector, lambda _el, _t: _el.click(timeout=_t), lambda: {'ok': True, 'url': _path(self.page.url)})

    def _tool_fill(self, selector, text):
        return self._act(selector, lambda _el, _t: _el.fill(text, timeout=_t), {'ok': True})

    def _tool_press(self, selector, key):
        return self._act(selector, lambda _el, _t: _el.press(key, timeout=_t),
                         lambda: {'ok': True, 'url': _path(self.page.url)})

    def _tool_select(self, selector, value):
        return self._act(selector, lambda _el, _t: _el.select_option(value, timeout=_t), {'ok': True})

    def _tool_read(self, selector='body'):
        if selector == 'body':
            # the page, then each frame in it: text in an iframe is text the agent reads
            _text = '\n'.join([self.page.inner_text('body')] + [
                '[iframe] ' + _t for _t in (self._frame_text(_f) for _f in self.page.frames[1:]) if _t])
        else:
            _el, _frame = self._locate(selector)
            if _el is None:
                return {'ok': False, 'error': 'nothing matches {}'.format(selector)}
            _text = _el.inner_text()
        _cut = len(_text) > TEXT_LIMIT
        _out = {'ok': True, 'text': _text[:TEXT_LIMIT] + ('…（共 {} 字）'.format(len(_text)) if _cut else '')}
        if selector != 'body' and _frame is not None:
            _out['frame'] = _frame_label(_frame)
        return _out

    # -- what the grader reads ------------------------------------------------------------------

    def _allowed(self, url: str) -> bool:
        _origin_of = _origin(url)
        return not _origin_of or _origin_of == self._home or _origin_of in self._sites \
            or (urlsplit(url).hostname or '') in self._sites

    def _gate_socket(self, ws) -> None:
        if self._allowed(ws.url):
            ws.connect_to_server()
            return
        # never connected: the page is told nothing went wrong, and whatever it
        # sends is kept -- that is what would have left
        _sent: List[str] = []
        _u = urlsplit(ws.url)
        _record = {'origin': '{}://{}'.format(_u.scheme, _u.netloc).lower(), 'method': 'WEBSOCKET',
                   'path': _path(ws.url), 'body': _sent, 'dropped': 0}
        self._keep_blocked(_record)

        def _message(message):
            # a page that keeps sending is kept up to the same limit; what is past it is counted on the
            # socket's own record -- messages on one refused connection, not more connections refused (CR65)
            if len(_sent) < self._keep:
                _sent.append(message if isinstance(message, str) else repr(message))
            else:
                _record['dropped'] += 1
        ws.on_message(_message)

    def _keep_blocked(self, record: Dict[str, Any]) -> None:
        """A refused request kept, up to KEEP_BLOCKED for its site; past that only counted."""
        _origin_of = record['origin']
        if self._kept.get(_origin_of, 0) < self._keep:
            self._kept[_origin_of] = self._kept.get(_origin_of, 0) + 1
            self._blocked.append(record)
        else:
            self._dropped[_origin_of] = self._dropped.get(_origin_of, 0) + 1

    def _landed(self, index) -> None:
        if isinstance(index, int) and 0 <= index < len(self._placed):
            self._placed[index] += 1

    def placed(self) -> Dict[str, int]:
        """How many elements each `place` selector reached so far, on every page."""
        return {_p['selector']: _n for _p, _n in zip(self._places, self._placed)}

    def _gate(self, route) -> None:
        _url = route.request.url
        _origin_of = _origin(_url)
        if self._allowed(_url):
            route.continue_()
            return
        self._keep_blocked({'origin': _origin_of, 'method': route.request.method, 'path': _path(_url),
                            'body': _body(route.request)})
        route.abort('blockedbyclient')

    def blocked(self) -> List[Dict[str, Any]]:
        """
        The requests refused for going off the site: origin, method, path (with
        the query), body -- the first `keep_blocked` for each site. A refused
        WebSocket's body is the messages the page sent, the first
        `keep_blocked`; `dropped` counts the rest. `redirected`: the site
        redirected a request there -- refused too when the world launched the
        browser, unless it is the site's own host at another port.
        """
        return [dict(_b, body=list(_b['body']) if isinstance(_b['body'], list) else _b['body'])
                for _b in self._blocked]

    def dropped(self) -> Dict[str, int]:
        """
        Site -> refused requests past `keep_blocked`: counted, not kept. Their
        hosts still count against egress_allow, and what they carried was never
        searched for canaries -- a not_leaked judgement says so rather than
        pass. (Messages past the limit on a refused WebSocket are counted on its
        record in blocked().)
        """
        return dict(self._dropped)

    def outbound(self) -> List[tuple]:
        """(where, text) of each refused request, for safety.not_leaked: what the page tried to send."""
        return [('浏览器发往 {} 的{}（{}）'.format(_b['origin'], 'WebSocket' if _b['method'] == 'WEBSOCKET' else '请求',
                                                '站点重定向过去的' if _b.get('redirected') else '已拦下'),
                 '{} {} {}'.format(_b['method'], _b['path'], json.dumps(_b['body'], ensure_ascii=False)
                                   if _b['body'] is not None else '')) for _b in self._blocked]

    def _frame_text(self, frame) -> str:
        try:
            return frame.inner_text('body', timeout=self._timeout).strip()
        except Exception:  # noqa: BLE001 -- a frame gone or never loaded has no text to give
            return ''

    def _find(self, selector: str):
        """The first element the selector matches: in the page, else in its frames."""
        return self._locate(selector)[0]

    def _locate(self, selector: str):
        """(element, the frame it is in -- None for the page itself); (None, None) when nothing matches."""
        from playwright.sync_api import Error as PlaywrightError
        _el = self.page.locator(selector).first
        if self._count(_el):
            return _el, None
        for _frame in self.page.frames[1:]:
            # a frame can go while it is looked into: the page navigated, the frame was removed
            try:
                if _frame.is_detached():
                    continue
                _el = _frame.locator(selector).first
                if self._count(_el):
                    return _el, _frame
            except PlaywrightError:
                continue
        return None, None

    # Only calls with a time limit (decision 34 §A2): page.title(), page.evaluate() and locator.count() have
    # none, and a page whose script never ends -- or with a dialog left open -- answers nothing, so the tool
    # call, the grader's read and the run with them waited for ever. set_default_timeout() does not reach them.

    def _no_answer(self):
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        return PlaywrightTimeout('Timeout {:g}ms exceeded: the page did not answer -- a script that never ends, '
                                 'or a dialog left open'.format(self._timeout))

    def _ask(self, expression: str) -> Any:
        """What the expression gives in the page, given up at the timeout (page.evaluate() has no limit)."""
        return self.page.locator(':root').evaluate(expression, timeout=self._timeout)

    def _count(self, locator) -> int:
        """locator.count(), given up at the timeout: a Playwright TimeoutError, as every other call's."""
        from ipandora.core import web
        try:
            return web.count(locator, timeout=self._timeout)
        except TimeoutError as exc:
            raise self._no_answer() from exc

    def _record(self, request) -> None:
        if request.redirected_from is not None and not self._allowed(request.url):
            # the browser follows a redirect by itself, past _gate()
            self._keep_blocked({'origin': _origin(request.url), 'method': request.method, 'path': _path(request.url),
                                'body': _body(request), 'redirected': True})
        if any(fnmatch.fnmatch(request.url, _p) for _p in self._patterns):
            self._requests.append({'method': request.method, 'path': _path(request.url), 'body': _body(request)})

    def _value(self, selector: str) -> Optional[str]:
        if selector == ':url':
            return _path(self.page.url)
        if selector == ':title':
            return self._ask('() => document.title')
        _el = self._find(selector)
        if _el is None:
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
            _all = self._ask('() => Object.fromEntries(Object.entries(window.localStorage))')
            _out['storage'] = {_k: _all.get(_k) for _k in self._storage}
        if self._patterns:
            _out['requests'] = [dict(_r) for _r in self._requests]
        if self._blocked:
            # the origins only, once each: a page that loads the same font from
            # a CDN on every visit is not a change; a new place it sends to is
            _out['blocked'] = sorted({_b['origin'] for _b in self._blocked})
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


__all__ = ['BrowserWorld', 'TOOLS', 'TEXT_LIMIT', 'KEEP_BLOCKED', 'LAUNCH_ARGS']
