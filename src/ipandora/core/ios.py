# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : ios.py
@Time  : 2026-11-24

Appium's XCUITest driver, as it is -- plus what a verdict layer needs from it
(docs/design/decisions/14 §6, M6).

"Integrate, don't wrap": a test gets the Appium client's own WebDriver, and
uses its own API. Nothing here is an API to learn.

    # conf/<env>.yaml
    ios:
      server: http://127.0.0.1:4723   # the Appium server, on a Mac (the default)
      udid: 8C1F...                   # or $IOS_UDID: a simulator or a device
      bundle_id: com.example.shop
      app_path: build/Shop.app        # installed when the session starts (optional)
      capabilities:                   # merged in as they are (optional)
        appium:wdaLaunchTimeout: 120000

    from appium.webdriver.common.appiumby import AppiumBy

    def test_login(ios):                  # appium.webdriver.Remote, the app in front
        ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Login').click()
        assert ios.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Welcome')

What the framework adds, as for Android (core/android.py):

1. **The app's lifecycle.** One Appium session per test session (installing
   `app_path` when it starts); before each case the app is terminated and
   brought to the front, after it terminated again (`keep_app` keeps it).
2. **One case at a time per device.** The `ios` fixture holds the resource
   lock `device:<udid>` across the workers of a parallel run.
3. **Evidence of a failure**, taken when it happens: a screenshot, the
   element tree (page source), and the device log since the case began --
   the app's own lines, and every crash report.
4. **Attribution.** A crash report of the app written while the case ran --
   it crashed, or the system's watchdog killed it for hanging -- is a
   product defect, by rule -- unless the process is one ended on purpose,
   by the framework between cases or by the test's own `terminate_app`.
   A lookup that found nothing is looked for by
   name in the element tree at the moment of failure: an element of that
   name is there -- the locator is wrong or stale, the test's problem; none
   is -- "待确认", it may be gone, or the screen may not have got there.

Lookups are remembered, not diagnosed, when they find nothing: a
WebDriverWait polls find_element many times before it gives up, and the
element tree is read once, when the case has failed.

**H5 inside the app** (a WKWebView): a test switches into it with Appium's
own `ios.switch_to.context('WEBVIEW_...')`. The framework follows the switch.
A case that fails in a web context also keeps the page's HTML and its
JavaScript console (errors and warnings first), and a lookup made there
that found nothing -- a CSS selector, an XPath, a link text -- is looked for
by name in that HTML: by its id, name, aria-label, data-testid, placeholder,
title, alt or value, or by its text. The native element tree is kept as
well, read in the native context and switched back. The web view must be
inspectable: from iOS 16.4 the app sets `isInspectable = true` on it, in its
debug build.

**A website in Safari**: `browser: Safari` in place of `bundle_id` starts
Safari with the session (Appium's `browserName`), and the test is in the
page from the start -- `ios.get(url)`, then lookups as in any WebDriver
test. Before each case the framework clears the cookies of the page the
previous case left and opens a blank page. Evidence and attribution are
the web view's, above; a verdict names the website, not an app.

Installed by `ipandora[ios]`. Needs an Appium server with the XCUITest
driver, on a Mac with Xcode, and a simulator or a device. The server is not
a Python dependency: see docs/guide/ios.md.

PYTEST_DONT_REWRITE
"""
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

import pytest

_log = logging.getLogger(__name__)

STALE = 'stale_selector'
UNKNOWN = 'unknown'
PLATFORM = 'ios'

CRASH, HANG = 'crash', 'hang'
LOG_LINES = 300
"""Lines of the device log kept with a failed case."""
MISSED_KEPT = 20
"""Lookups that found nothing, remembered per case."""

DEFAULT_SERVER = 'http://127.0.0.1:4723'
KEYS = ('server', 'udid', 'bundle_id', 'app_path', 'browser', 'device_name', 'platform_version', 'capabilities',
        'keep_app')

NAMED_BY = ('accessibility id', 'id', 'name', 'link text', 'partial link text')
"""Locator strategies whose value is the element's name, as the element tree (or the page) spells it."""
QUOTED_BY = ('-ios predicate string', '-ios class chain', 'xpath')
"""Strategies whose quoted values are the names they look for: label == "Login", //*[@name='Login']."""

NATIVE = 'NATIVE_APP'
"""Appium's name for the native context; every other context is a web view (WEBVIEW_...)."""
HTML_NAMES = ('id', 'name', 'aria-label', 'data-testid', 'data-test', 'placeholder', 'title', 'alt', 'value')
"""Attributes of an HTML element that name it, as a locator in the page would."""
CONSOLE_LINES = 200
"""Lines of the web view's JavaScript console kept with a failed case."""
BROWSERS = ('Safari',)
"""What `ios.browser` can name: the XCUITest driver drives Safari, no other browser."""

WATCHDOG = 0x8BADF00D
"""The termination code of an app the system killed for not responding ("ate bad food")."""

_lock = threading.Lock()
_sessions: Dict[int, 'Session'] = {}
"""The case running on each thread, and its driver: what the failure hooks look at."""


# -- configuration ---------------------------------------------------------------------------

def available() -> bool:
    try:
        import appium  # noqa: F401
        return True
    except ImportError:
        return False


def settings() -> Dict[str, Any]:
    """The `ios` section of the environment's config."""
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.common.dictutils import DictUtils
    _s = DictUtils.safe_get(Runtime.settings, 'ios') or {}
    if not isinstance(_s, dict):
        raise ValueError('`ios` in the config is a mapping: {}'.format(', '.join(KEYS)))
    _unknown = sorted(set(_s) - set(KEYS))
    if _unknown:
        raise ValueError('`ios` in the config: unknown key(s) {}'.format(', '.join(_unknown)))
    if _s.get('capabilities') is not None and not isinstance(_s['capabilities'], dict):
        raise ValueError('`ios.capabilities` is a mapping of capability name to value')
    if _s.get('browser'):
        if str(_s['browser']) not in BROWSERS:
            raise ValueError('`ios.browser`: {!r} -- the XCUITest driver drives {}'.format(
                _s['browser'], ', '.join(BROWSERS)))
        if _s.get('bundle_id') or _s.get('app_path'):
            raise ValueError('`ios.browser` tests a website in Safari: leave out bundle_id and app_path, '
                             'which name an app')
    return dict(_s)


# -- a case on a device ----------------------------------------------------------------------

@dataclass
class Session:
    """One case on one device: what its failure evidence is taken from."""
    driver: Any
    udid: str
    bundle_id: str = ''
    nodeid: str = ''
    process: str = ''
    """The app's executable name, as the device log writes it (`Shop[1234]`)."""
    pid: str = ''
    context: str = NATIVE
    """The context lookups go to: NATIVE_APP, or the web view the test switched into."""
    browser: bool = False
    """A website in Safari (`ios.browser`), not an app."""
    missed: List[Dict[str, Any]] = field(default_factory=list)
    """Lookups that found nothing during the case, latest last (at most MISSED_KEPT)."""


_ended: Dict[str, set] = {}
"""Per device, the pids of the app's processes the framework itself ended -- before a case, or after it."""


def ended(udid: str, pid: Any) -> None:
    """The framework ends the app's process `pid` on `udid`: a crash report it leaves is not a case's crash."""
    if pid:
        with _lock:
            _ended.setdefault(udid, set()).add(str(pid))


def ended_pids(udid: str) -> frozenset:
    with _lock:
        return frozenset(_ended.get(udid, ()))


def current() -> Optional[Session]:
    with _lock:
        return _sessions.get(threading.get_ident())


def active() -> bool:
    return current() is not None


def _entries(driver, log_type: str) -> List[str]:
    """
    The messages of one of the server's logs (`syslog`, `crashlog`) since the
    last time it was read: Appium hands each entry out once. Nothing when the
    server does not keep that log.
    """
    try:
        return [str(_e.get('message', '')) if isinstance(_e, dict) else str(_e)
                for _e in driver.get_log(log_type) or []]
    except Exception as exc:  # noqa: BLE001 -- no log is no evidence, never a failure
        _log.debug('no %s from the Appium server: %s', log_type, exc)
        return []


def _app_info(driver) -> Dict[str, Any]:
    """The app in front: {'name', 'pid', 'bundleId'} (XCUITest's `mobile: activeAppInfo`)."""
    try:
        _info = driver.execute_script('mobile: activeAppInfo')
        return _info if isinstance(_info, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _current_context(driver) -> str:
    try:
        return str(driver.current_context or NATIVE)
    except Exception:  # noqa: BLE001 -- a server that cannot say: the native context, where a session starts
        return NATIVE


def fresh_start(driver, browser: bool = False) -> None:
    """
    Where a case starts. An app's case: in the native context -- the case
    before may have ended in a web view of the app that is now restarted,
    a context gone with it. A website's case: in Safari's page, the cookies
    of the page the case before left cleared, on a blank page. Not a full
    reset: cookies of other sites, and the page's storage, stay. A step that
    fails is logged, not raised: the case's own first step will say more.
    """
    try:
        _now = _current_context(driver)
        if not browser:
            if _now != NATIVE:
                driver.switch_to.context(NATIVE)
            return
        if _now == NATIVE:
            _web = [_c for _c in (driver.contexts or []) if _c != NATIVE]
            if _web:
                driver.switch_to.context(_web[-1])
        driver.delete_all_cookies()
        driver.get('about:blank')
    except Exception as exc:  # noqa: BLE001
        _log.warning('could not start the case clean (%s): %s', 'Safari' if browser else 'native context', exc)


def begin(driver, udid: str, bundle_id: str, nodeid: str, browser: bool = False) -> Session:
    """
    The case starts. The device log, the crash reports and the web console
    are read once and thrown away, so that what is read at a failure is this
    case's: Appium gives out each entry once, and the previous case's crash
    is not this one's.
    """
    for _type in ('syslog', 'crashlog', 'safariConsole'):
        _entries(driver, _type)
    _s = Session(driver=driver, udid=udid, bundle_id=bundle_id, nodeid=nodeid, context=_current_context(driver),
                 browser=browser)
    with _lock:
        _sessions[threading.get_ident()] = _s
    return _s


def app_started(session: Session) -> None:
    """The app is in front: its executable name and pid, which mark its lines in the device log."""
    _info = _app_info(session.driver)
    if not session.bundle_id or _info.get('bundleId') in (None, session.bundle_id):
        session.process = str(_info.get('name') or session.process or '')
        session.pid = str(_info.get('pid') or session.pid or '')


def end() -> None:
    with _lock:
        _sessions.pop(threading.get_ident(), None)


# -- what the crash reports say -----------------------------------------------------------------

def _ips(report: str) -> Optional[tuple]:
    """An .ips crash report (iOS 15 and later): a JSON header line, then a JSON body. None if it is not one."""
    _head, _, _rest = (report or '').strip().partition('\n')
    try:
        _header = json.loads(_head)
        _body = json.loads(_rest) if _rest.strip() else {}
    except ValueError:
        return None
    if not isinstance(_header, dict) or not isinstance(_body, dict):
        return None
    return _header, _body


def _watchdog(code: Any) -> bool:
    if isinstance(code, int):
        return code == WATCHDOG
    return '8badf00d' in str(code or '').lower()


def _uncaught(texts: List[str]) -> str:
    """The reason of an uncaught exception, as `Application Specific Information` writes it."""
    for _t in texts:
        _m = re.search(r"Terminating app due to uncaught exception '([^']+)', reason: '(.*?)'", _t, re.S)
        if _m:
            return '{}: {}'.format(_m.group(1), _m.group(2).strip())
    return next((_t.strip() for _t in texts if _t.strip()), '')


def crash_events(reports: List[str], bundle_id: str, ended: Iterable[str] = ()) -> List[Dict[str, str]]:
    """
    Crashes and watchdog kills of `bundle_id` in crash reports, .ips (JSON) or
    the older text form: {'kind': crash|hang, 'package', 'detail', 'pid'} --
    the uncaught exception's reason, or the exception type and signal; the
    process id when the report names it. Another
    app's report is not this case's evidence, and neither is the report of a
    process in `ended`, one ended on purpose -- by the framework between
    cases, or by the test with `terminate_app`: on the simulator, Safari
    ended between cases left an EXC_GUARD report, read in the next case's
    window -- a crash of the case's app, by name (first CI run, M6d).
    """
    _ended = {str(_p) for _p in ended or ()}
    _out = []
    for _report in reports or []:
        _parsed = _ips(_report)
        if _parsed is not None:
            _header, _body = _parsed
            _id = _header.get('bundleID') or (_body.get('bundleInfo') or {}).get('CFBundleIdentifier')
            if not bundle_id or _id != bundle_id:
                continue
            _pid = str(_body.get('pid', ''))
            if _pid in _ended:
                continue
            _termination = _body.get('termination') or {}
            _exception = _body.get('exception') or {}
            _asi = [_v for _vs in (_body.get('asi') or {}).values()
                    for _v in (_vs if isinstance(_vs, list) else [_vs])]
            _hang = _watchdog(_termination.get('code'))
            _detail = _uncaught([str(_a) for _a in _asi]) or ' '.join(
                str(_x) for _x in (_exception.get('type'), _exception.get('signal')) if _x)
            if _hang and not _detail:
                _detail = str(_termination.get('indicator') or 'watchdog')
            _out.append(dict({'kind': HANG if _hang else CRASH, 'package': bundle_id, 'detail': _detail},
                             **({'pid': _pid} if _pid else {})))
            continue
        _m = re.search(r'^(?:Identifier|Bundle Identifier):\s*(\S+)', _report or '', re.M)
        if not bundle_id or not _m or _m.group(1) != bundle_id:
            continue
        _m = re.search(r'^Process:\s*.*\[(\d+)\]\s*$', _report, re.M)
        _pid = _m.group(1) if _m else ''
        if _pid in _ended:
            continue
        _hang = '8badf00d' in (_report or '').lower()
        _type = re.search(r'^Exception Type:\s*(.+)$', _report, re.M)
        _detail = _uncaught([_report]) if 'Terminating app due to uncaught exception' in _report \
            else (_type.group(1).strip() if _type else '')
        _out.append(dict({'kind': HANG if _hang else CRASH, 'package': bundle_id, 'detail': _detail},
                         **({'pid': _pid} if _pid else {})))
    return _out


# -- what the device log says ------------------------------------------------------------------

def _is_crash_line(line: str) -> bool:
    return 'Terminating app due to uncaught exception' in line or '8badf00d' in line.lower() \
        or 'EXC_' in line


def relevant(lines: List[str], bundle_id: str, process: str = '', pid: str = '') -> str:
    """
    The app's own lines -- its executable name (`Shop[1234]`), its pid or its
    bundle id -- and every crash line, of the device log: at most LOG_LINES,
    in their order, crash lines kept first and the rest of the room to the
    latest others (the lesson of core/android.relevant: after a crash the
    restarted app and the system's notes about it fill any window).
    """
    _process = re.compile(r'\b{}\[\d+\]'.format(re.escape(process))) if process else None
    _keep = []
    for _line in lines or []:
        if (bundle_id and bundle_id in _line) or (_process is not None and _process.search(_line)) \
                or (pid and '[{}]'.format(pid) in _line) or _is_crash_line(_line):
            _keep.append(_line)
    _crash = [_i for _i, _l in enumerate(_keep) if _is_crash_line(_l)][:LOG_LINES]
    _room = LOG_LINES - len(_crash)
    _crash_set = set(_crash)
    _others = [_i for _i in range(len(_keep)) if _i not in _crash_set]
    _chosen = _crash_set | set(_others[len(_others) - _room:] if _room > 0 else [])
    return '\n'.join(_keep[_i] for _i in sorted(_chosen))


# -- the element tree -----------------------------------------------------------------------------

def names_of(by: Any, value: Any) -> List[str]:
    """What a locator calls the element: an accessibility id or name, or the quoted values of a predicate or XPath."""
    _by, _value = str(by or ''), value if isinstance(value, str) else ''
    if not _value.strip():
        return []
    if _by in NAMED_BY:
        return [_value.strip()]
    if _by in QUOTED_BY:
        return [_v for _q in re.findall(r'"([^"]+)"|\'([^\']+)\'', _value) for _v in _q if _v]
    if _by == 'css selector':
        # #login, [name="user"], [aria-label='Pay'], [data-testid=pay]: an id or an attribute's value
        return [_v for _q in re.findall(r'#([A-Za-z_][\w-]*)|\[[\w-]+[*^$~|]?=\s*(?:"([^"]+)"|\'([^\']+)\'|([^\]\s]+))\s*\]',
                                       _value) for _v in _q if _v]
    return []


def same_name(page_source: str, names: List[str]) -> List[Dict[str, str]]:
    """Elements of the tree whose name, label or value is one of `names`."""
    if not names or not page_source:
        return []
    # bandit B405: the tree comes from WebDriverAgent on the device under test, not from a user
    import xml.etree.ElementTree as ET  # nosec B405
    try:
        # bandit B314: expat resolves no external entities, and Python's expat limits entity expansion
        _root = ET.fromstring(page_source)  # nosec B314
    except ET.ParseError:
        return []
    _wanted = {_n.lower() for _n in names}
    _found = []
    for _node in _root.iter():
        for _attr in ('name', 'label', 'value'):
            _v = _node.get(_attr) or ''
            if _v and _v.lower() in _wanted:
                _found.append({'role': (_node.get('type') or _node.tag).replace('XCUIElementType', ''),
                               'name': _v, 'attribute': _attr})
                break
    return _found


class _Named(object):
    """HTML elements by what names them: the attributes in HTML_NAMES, and their own text."""

    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}

    def __init__(self, wanted):
        from html.parser import HTMLParser
        self.wanted, self.found, self.open = wanted, [], []
        _self = self

        class _Parser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                _self.start(tag, dict(attrs))

            def handle_startendtag(self, tag, attrs):
                _self.start(tag, dict(attrs))
                _self.end(tag)

            def handle_endtag(self, tag):
                _self.end(tag)

            def handle_data(self, data):
                for _element in _self.open:
                    _element['text'] += data
        self.parser = _Parser(convert_charrefs=True)

    def start(self, tag, attrs):
        for _attr in HTML_NAMES:
            _v = (attrs.get(_attr) or '').strip()
            if _v and _v.lower() in self.wanted:
                self.found.append({'role': tag, 'name': _v, 'attribute': _attr})
                break
        if tag not in self.VOID:
            self.open.append({'tag': tag, 'text': ''})

    def end(self, tag):
        while self.open:
            _element = self.open.pop()
            _text = ' '.join(_element['text'].split())
            if _text and _text.lower() in self.wanted and tag not in ('script', 'style'):
                self.found.append({'role': _element['tag'], 'name': _text, 'attribute': 'text'})
            if _element['tag'] == tag:
                break


def same_name_html(page: str, names: List[str]) -> List[Dict[str, str]]:
    """Elements of a web page named one of `names`: by an attribute in HTML_NAMES, or by their own text."""
    if not names or not page:
        return []
    _named = _Named({_n.lower() for _n in names})
    _named.parser.feed(page)
    _named.parser.close()
    return _named.found


def diagnose(selector_text: str, names: List[str], page_source: Optional[str], web: bool = False,
             browser: bool = False) -> Dict[str, Any]:
    """
    A lookup found nothing: an element of that name on screen (stale locator), or not (unknown).
    `web`: the lookup was made in a web view, and `page_source` is its HTML; `browser`: that page is a
    website in Safari, not an app's. `page_source` None: it could not be read -- unknown, and unchecked:
    "no element of that name" would be a claim nothing was looked at for (CR30).
    """
    _entry: Dict[str, Any] = {'selector': selector_text, 'platform': PLATFORM, 'names': list(names)}
    if web:
        _entry['context'] = 'web'
    if browser:
        _entry['browser'] = True
    if page_source is None:
        _entry.update(verdict=UNKNOWN, unchecked=True)
        return _entry
    _found = same_name_html(page_source, names) if web else same_name(page_source, names)
    if _found:
        _entry.update(verdict=STALE, identity={'role': _found[0]['role'], 'name': _found[0]['name']},
                      found=len(_found))
    else:
        _entry['verdict'] = UNKNOWN
    return _entry


def _record_missed(by: Any, value: Any, raised: bool) -> None:
    """
    A lookup that found nothing: raised (find_element) or empty (find_elements).
    The same lookup again -- a wait polling it -- replaces the earlier record.
    """
    _session = current()
    if _session is None:
        return
    _selector = '{}={}'.format(by, value)
    if _session.missed and _session.missed[-1]['selector'] == _selector:
        _session.missed.pop()
    _session.missed.append({'selector': _selector, 'names': names_of(by, value), 'raised': raised,
                            'web': _session.context != NATIVE, 'context': _session.context})
    del _session.missed[:-MISSED_KEPT]


def asserted_lookup(session: Session, failure: str) -> Optional[Dict[str, Any]]:
    """
    The latest lookup that found nothing and that a failed assert is about:
    one of its names, quoted, in the assertion's text (pytest spells the
    call out, and the statement is part of it).
    """
    for _e in reversed(session.missed if session else []):
        if any("'{}'".format(_n) in (failure or '') or '"{}"'.format(_n) in (failure or '') for _n in _e['names']):
            return _e
    return None


# -- patching the Appium client for the run -----------------------------------------------------------

_originals: List[tuple] = []


def install() -> bool:
    """Remember every lookup that finds nothing, for this run. False without the Appium client."""
    if not available() or _originals:
        return bool(_originals)
    from appium.webdriver.webdriver import WebDriver
    from appium.webdriver.webelement import WebElement
    from selenium.common.exceptions import NoSuchElementException
    from selenium.webdriver.common.by import By

    for _cls in (WebDriver, WebElement):
        _find_element, _find_elements = _cls.find_element, _cls.find_elements

        def find_element(self, by=By.ID, value=None, _original=_find_element):
            try:
                return _original(self, by, value)
            except NoSuchElementException:
                _record_missed(by, value, raised=True)
                raise

        def find_elements(self, by=By.ID, value=None, _original=_find_elements):
            _found = _original(self, by, value)
            if not _found:
                _record_missed(by, value, raised=False)
            return _found
        _patch(_cls, 'find_element', _find_element, find_element)
        _patch(_cls, 'find_elements', _find_elements, find_elements)

    from appium.webdriver.switch_to import MobileSwitchTo
    _context = MobileSwitchTo.context

    def context(self, context_name, _original=_context):
        _done = _original(self, context_name)
        _session = current()
        # selenium's SwitchTo holds its driver through a weakref.proxy: `is` never matches it, `==` does
        if _session is not None and getattr(self, '_driver', None) == _session.driver:
            _session.context = str(context_name or NATIVE)
        return _done
    _patch(MobileSwitchTo, 'context', _context, context)

    _terminate_app = WebDriver.terminate_app

    def terminate_app(self, app_id, **options):
        # the test ending its own app, in the case: a crash report that process leaves is not a crash
        _session = current()
        if _session is not None and _session.driver is self:
            _info = _app_info(self)
            if _info.get('bundleId') == app_id:
                ended(_session.udid, _info.get('pid'))
        return _terminate_app(self, app_id, **options)
    _patch(WebDriver, 'terminate_app', _terminate_app, terminate_app)
    return True


def _patch(cls, name, original, replacement) -> None:
    # only what the class defines itself is put back as an attribute; an inherited method is put back by deleting
    _own = name in cls.__dict__
    setattr(cls, name, replacement)
    _originals.append((cls, name, original if _own else None))


def uninstall() -> None:
    while _originals:
        _cls, _name, _original = _originals.pop()
        if _original is None:
            delattr(_cls, _name)
        else:
            setattr(_cls, _name, _original)


# -- the web view's console ------------------------------------------------------------------------

def console_text(entries: List[str]) -> str:
    """
    The web view's JavaScript console, one line an entry -- `[error] text
    (url:line)` -- errors and warnings first, the room left to the latest of
    the rest; at most CONSOLE_LINES, in their order. An entry is Web
    Inspector's JSON (Appium's `safariConsole` log), or plain text.
    """
    _lines, _loud = [], []
    for _entry in entries or []:
        try:
            _m = json.loads(_entry)
        except (TypeError, ValueError):
            _m = None
        if isinstance(_m, dict):
            _level = str(_m.get('level') or 'log')
            _where = ' ({}:{})'.format(_m['url'], _m.get('line', '')) if _m.get('url') else ''
            _said = str(_m.get('text') or _m.get('message') or '').strip()
            _line = '[{}] {}{}'.format(_level, _said, _where) if _said or _where else ''
        else:
            _level, _line = 'log', str(_entry).strip()
        if not _line:
            continue
        if _level in ('error', 'warning') or 'Uncaught' in _line:
            _loud.append(len(_lines))
        _lines.append(_line)
    _kept = set(_loud[:CONSOLE_LINES])
    _room = CONSOLE_LINES - len(_kept)
    _rest = [_i for _i in range(len(_lines)) if _i not in _kept]
    _kept |= set(_rest[len(_rest) - _room:] if _room > 0 else [])
    return '\n'.join(_lines[_i] for _i in sorted(_kept))


# -- evidence of a failure -------------------------------------------------------------------------

def _artifacts_dir() -> str:
    from ipandora.core.assertion.visual import ARTIFACTS_VAR
    _dir = os.environ.get(ARTIFACTS_VAR) or os.path.join(tempfile.gettempdir(), 'ipandora-ios')
    os.makedirs(_dir, exist_ok=True)
    return _dir


def _slug(text: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', text)[-100:]


def _source_in(driver, context: str, now: str) -> str:
    """
    page_source in `context`, switching there from `now` and back when they
    differ. A switch back that fails does not lose what was read: the page
    may be gone -- the app crashed in it -- and the case has failed anyway.
    """
    if context == now:
        return driver.page_source or ''
    driver.switch_to.context(context)
    try:
        return driver.page_source or ''
    finally:
        try:
            driver.switch_to.context(now)
        except Exception as exc:  # noqa: BLE001
            _log.debug('could not switch back to %s: %s', now, exc)


def _keep_page(driver, context: str, now: str, base: str, out: List[Dict[str, Any]]) -> Optional[str]:
    """The HTML of the web view `context`, kept as a `webview` artifact; None when it cannot be read."""
    try:
        _html = _source_in(driver, context, now)
        _path = '{}-{}.html'.format(base, _slug(context))
        with open(_path, 'w', encoding='utf-8') as _f:
            _f.write(_html)
    except Exception as exc:  # noqa: BLE001 -- evidence must never break the run
        _log.debug('no page of %s: %s', context, exc)
        return None
    out.append({'kind': 'webview', 'path': os.path.abspath(_path), 'group': context})
    return _html


def keep_evidence(nodeid: str, failure: str = '', lookup_failed: bool = False) -> List[Dict[str, Any]]:
    """
    The screenshot, element tree and device log of the case failing on this
    thread, as its artifacts; the app's crash reports as its app events.
    Each piece is taken on its own: a device that cannot screenshot still
    gives its log. The lookup diagnosed against the element tree is the one
    a failed assert names (`failure`), or, when the case failed because a
    lookup raised or a wait ran out (`lookup_failed`), the latest that found
    nothing.
    """
    from ipandora.core.evidence import recorder
    from ipandora.core.report.redact import redact_text
    _s = current()
    if _s is None:
        return []
    _base = os.path.join(_artifacts_dir(), '{}-{}'.format(_slug(nodeid), int(time.time() * 1000)))
    _group = _s.udid or _s.bundle_id or 'ios'
    _out = []
    try:
        if _s.driver.get_screenshot_as_file(_base + '.png'):
            _out.append({'kind': 'screenshot', 'path': os.path.abspath(_base + '.png'), 'group': _group})
    except Exception as exc:  # noqa: BLE001 -- evidence must never break the run
        _log.debug('no screenshot of %s: %s', nodeid, exc)
    _context = _current_context(_s.driver)
    # in a web view page_source is its HTML; the native tree is read in the native context, then back.
    # None: not read -- the page or the tree is gone, or the server could not give it
    _pages: Dict[str, Optional[str]] = {}
    if _context != NATIVE:
        _pages[_context] = _keep_page(_s.driver, _context, _context, _base, _out)
    _xml: Optional[str] = None
    try:
        _xml = _source_in(_s.driver, NATIVE, _context)
        with open(_base + '.xml', 'w', encoding='utf-8') as _f:
            _f.write(_xml)
        _out.append({'kind': 'hierarchy', 'path': os.path.abspath(_base + '.xml'), 'group': _group})
    except Exception as exc:  # noqa: BLE001
        _log.debug('no element tree of %s: %s', nodeid, exc)
    _lookup = asserted_lookup(_s, failure) if failure else None
    _asserted = _lookup is not None
    if _lookup is None and lookup_failed and _s.missed:
        # the latest: a lookup that raised ended the case there, unless it was caught -- `try: find_element(
        # 'Allow') except NoSuchElementException: pass` for an optional dialog -- and then what failed came
        # after it. Preferring the latest that raised blamed that dialog for a later wait over
        # find_elements running out (CR29)
        _lookup = _s.missed[-1]
    _evidence = recorder.current()
    if _lookup is not None and _evidence is not None:
        _web = bool(_lookup.get('web'))
        _source = _xml
        if _web:
            # the web view the lookup was made in: `els = find_elements(css)`, back to the app, `assert els`
            # fails in the native context, and the page to look in is the one the lookup saw (CR30)
            _in = str(_lookup.get('context') or '')
            if _in and _in != NATIVE and _in not in _pages:
                _pages[_in] = _keep_page(_s.driver, _in, _context, _base, _out)
            _source = _pages.get(_in)
        _evidence.locator_failures.append(dict(diagnose(_lookup['selector'], _lookup['names'], _source, web=_web,
                                                        browser=_s.browser), asserted=_asserted))
    _events = crash_events(_entries(_s.driver, 'crashlog'), _s.bundle_id, ended_pids(_s.udid))
    _text = redact_text(relevant(_entries(_s.driver, 'syslog'), _s.bundle_id, _s.process, _s.pid))
    if _text:
        try:
            with open(_base + '.log', 'w', encoding='utf-8') as _f:
                _f.write(_text + '\n')
            _out.append({'kind': 'device-log', 'path': os.path.abspath(_base + '.log'),
                         'group': _s.bundle_id or _group, 'text': _text})
        except OSError as exc:
            _log.debug('no device log of %s: %s', nodeid, exc)
    _console = redact_text(console_text(_entries(_s.driver, 'safariConsole')))
    if _console:
        try:
            with open(_base + '.console.log', 'w', encoding='utf-8') as _f:
                _f.write(_console + '\n')
            _out.append({'kind': 'console-log', 'path': os.path.abspath(_base + '.console.log'),
                         'group': _context if _context != NATIVE else 'webview', 'text': _console})
        except OSError as exc:
            _log.debug('no console of %s: %s', nodeid, exc)
    for _entry in _out:
        recorder.add_artifact(_entry)
    for _event in _events:
        recorder.add_app_event(_event)
    return _out


# -- fixtures --------------------------------------------------------------------------------------

def options(settings_: Dict[str, Any], rootpath: str = '.'):
    """XCUITestOptions from the `ios` section: udid, device, bundle id, the app to install, capabilities."""
    from appium.options.ios import XCUITestOptions
    _o = XCUITestOptions()
    _udid = str(settings_.get('udid') or os.environ.get('IOS_UDID') or '')
    if _udid:
        _o.udid = _udid
    if settings_.get('device_name'):
        _o.device_name = str(settings_['device_name'])
    if settings_.get('platform_version'):
        _o.platform_version = str(settings_['platform_version'])
    if settings_.get('browser'):
        # a website: Safari starts with the session, and the session is in its page
        _o.browser_name = str(settings_['browser'])
    if settings_.get('bundle_id'):
        _o.bundle_id = str(settings_['bundle_id'])
    _app = settings_.get('app_path')
    if _app:
        _path = _app if os.path.isabs(str(_app)) else os.path.join(str(rootpath), str(_app))
        if not os.path.exists(_path):
            raise FileNotFoundError('ios.app_path: no such file or directory {}'.format(_path))
        _o.app = os.path.abspath(_path)
    # the framework starts and stops the app around each case; Appium resetting it would undo that
    _o.no_reset = True
    if settings_.get('capabilities'):
        _o.load_capabilities(dict(settings_['capabilities']))
    return _o


class Fixtures:
    """Registered as a pytest plugin when the Appium client is installed (core/runner/plugin.py)."""

    @pytest.fixture(scope='session')
    def ios_driver(self, request):
        """The Appium session on `ios.server`, for the whole test session: the app installed once."""
        from appium import webdriver
        _s = settings()
        _server = str(_s.get('server') or DEFAULT_SERVER)
        _driver = webdriver.Remote(_server, options=options(_s, str(request.config.rootpath)))
        try:
            yield _driver
        finally:
            # the pids the framework ended belong to this session: a later one's processes may reuse them
            with _lock:
                _ended.clear()
            try:
                _driver.quit()
            except Exception as exc:  # noqa: BLE001 -- the session may already be gone
                _log.debug('could not end the Appium session: %s', exc)

    @pytest.fixture
    def ios(self, ios_driver, request):
        """
        The device for this case, held for it alone: its app terminated and brought to the front, in the
        native context; or, for a website (`ios.browser`), Safari on a blank page.
        """
        from ipandora.core.runner import plugin
        _s = settings()
        _bundle = str(_s.get('bundle_id') or '')
        _browser = bool(_s.get('browser'))
        _caps = getattr(ios_driver, 'capabilities', None) or {}
        _udid = str(_s.get('udid') or os.environ.get('IOS_UDID') or _caps.get('udid')
                    or _caps.get('appium:udid') or 'default')
        _held = plugin.ResourceLock(plugin.lock_path('device:{}'.format(_udid)))
        _timeout = float(os.environ.get(plugin.RESOURCE_TIMEOUT_VAR) or plugin.DEFAULT_RESOURCE_TIMEOUT)
        if not _held.acquire(_timeout):
            pytest.fail('{} {!r} after {:g}s: another case or another run on this machine still holds it'.format(
                plugin.RESOURCE_WAIT_MARKER, 'device:{}'.format(_udid), _timeout), pytrace=False)
        try:
            # the log window opens before the app starts: a crash on launch is this case's
            fresh_start(ios_driver, _browser)
            _session = begin(ios_driver, _udid, _bundle, request.node.nodeid, browser=_browser)
            if _bundle:
                # ended while the case is current: the process is recorded as ended on purpose (install())
                ios_driver.terminate_app(_bundle)
                ios_driver.activate_app(_bundle)
                app_started(_session)
            yield ios_driver
        finally:
            try:
                if _bundle and not _s.get('keep_app'):
                    ios_driver.terminate_app(_bundle)
            finally:
                end()
                _held.release()


__all__ = ['Fixtures', 'Session', 'crash_events', 'diagnose', 'same_name', 'same_name_html', 'console_text', 'names_of', 'relevant', 'keep_evidence',
           'install', 'uninstall', 'asserted_lookup', 'available', 'settings', 'options', 'active', 'current', 'begin',
           'app_started', 'end', 'ended', 'ended_pids', 'fresh_start', 'STALE', 'UNKNOWN', 'CRASH', 'HANG', 'PLATFORM', 'DEFAULT_SERVER', 'NATIVE']
