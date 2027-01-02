# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : android.py
@Time  : 2026-11-07

uiautomator2, as it is -- plus what a verdict layer needs from it
(docs/design/decisions/14 §5, M5).

"Integrate, don't wrap": a test gets uiautomator2's own Device, and uses its
own API. Nothing here is an API to learn.

    # conf/<env>.yaml
    android:
      serial: emulator-5554        # or $ANDROID_SERIAL; empty: the one device attached
      package: com.example.shop
      app_path: build/shop.apk     # installed once per session (optional)
      clear_data: false            # `pm clear` before each case

    def test_login(android):                     # uiautomator2.Device, the app started
        android(text='Login').click()
        assert android(resourceId='com.example.shop:id/welcome').exists

What the framework adds:

1. **The app's lifecycle.** Installed once per session, started before each
   case (its data cleared first with `clear_data`), stopped after.
2. **One case at a time per device.** The `android` fixture holds the
   resource lock `device:<serial>` across the workers of a parallel run, so
   two workers given the same device take turns.
3. **Evidence of a failure**, taken when it happens: a screenshot, the
   widget tree, and the device log since the case began -- the app's own
   lines and every crash or ANR.
4. **Attribution.** The app crashed or stopped responding (FATAL EXCEPTION or
   ANR of its package in the log) -- a product defect, by rule. A widget a
   selector did not find is looked for by name in the widget tree at that
   moment: a widget of that name is there -- the selector is wrong or stale,
   the test's problem; none is -- "待确认", it may be gone, or the screen may
   not have got there.

**H5 inside the app** (a WebView): uiautomator2 has no web context, so the
`android_webview` fixture hands the test a function that attaches Selenium's
own Chrome driver, through chromedriver, to the WebView of the running app
(`android.chromedriver` names the binary, which must match the device's
WebView version). From there the test uses Selenium as it is. A case that
fails also keeps each attached page's HTML and JavaScript console, and a
lookup made there that found nothing -- a CSS selector, an XPath, a link
text -- is looked for by name in that HTML (core/webpage.py, as on iOS). The
WebView must be debuggable: the app's debug build calls
`WebView.setWebContentsDebuggingEnabled(true)`; on an emulator every WebView is.

The fixture is `android`, not `device`: pytest-playwright already has a
session fixture named `device` (the browser's device emulation), and taking
the name broke every web case. `android_device` is the session's Device,
without the per-case lifecycle or lock.

Installed by `ipandora[android]`; needs adb (bundled by adbutils) and a device
or an emulator.

PYTEST_DONT_REWRITE
"""
import logging
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pytest

_log = logging.getLogger(__name__)

STALE = 'stale_selector'
UNKNOWN = 'unknown'
PLATFORM = 'android'

CRASH, ANR = 'crash', 'anr'
LOG_LINES = 300
"""Lines of the device log kept with a failed case."""
EMPTY_KEPT = 20
"""Empty lookups remembered per case."""

KEYS = ('serial', 'package', 'app_path', 'clear_data', 'keep_app', 'chromedriver', 'browser')
BROWSERS = {'Chrome': 'com.android.chrome'}
"""What `android.browser` can name, and its package: a website in the phone's own browser."""
WEBVIEW_TIMEOUT = 30.0
"""Seconds android_webview's attach() waits for the app's WebView to come up."""
MISMATCH = re.compile(r'only supports Chrome version|Current browser version is', re.I)
"""chromedriver's words for a WebView of another version: no wait makes that attach."""

NAME_KEYS = ('text', 'textContains', 'textStartsWith', 'description', 'descriptionContains',
             'descriptionStartsWith', 'resourceId')
"""Selector fields that name a widget, as a person would read it on screen or in the layout."""

_lock = threading.Lock()
_sessions: Dict[int, 'Session'] = {}
"""The case running on each thread, and its device: what the failure hooks look at."""


# -- configuration ---------------------------------------------------------------------------

def available() -> bool:
    try:
        import uiautomator2  # noqa: F401
        return True
    except ImportError:
        return False


def settings() -> Dict[str, Any]:
    """The `android` section of the environment's config."""
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.common.dictutils import DictUtils
    _s = DictUtils.safe_get(Runtime.settings, 'android') or {}
    if not isinstance(_s, dict):
        raise ValueError('`android` in the config is a mapping: {}'.format(', '.join(KEYS)))
    _unknown = sorted(set(_s) - set(KEYS))
    if _unknown:
        raise ValueError('`android` in the config: unknown key(s) {}'.format(', '.join(_unknown)))
    if _s.get('browser'):
        if str(_s['browser']) not in BROWSERS:
            raise ValueError('`android.browser`: {!r} -- chromedriver drives {} on Android'.format(
                _s['browser'], ', '.join(BROWSERS)))
        if _s.get('package') or _s.get('app_path'):
            raise ValueError('`android.browser` tests a website in the phone\'s browser: leave out package and '
                             'app_path, which name an app')
    return dict(_s)


# -- a case on a device ----------------------------------------------------------------------

@dataclass
class Session:
    """One case on one device: what its failure evidence is taken from."""
    device: Any
    serial: str
    package: str = ''
    nodeid: str = ''
    since: str = ''
    """Device time when the case began, as logcat -T reads it (seconds.millis since the epoch)."""
    pids: List[str] = field(default_factory=list)
    empty: List[Dict[str, Any]] = field(default_factory=list)
    """Lookups that came back empty during the case, latest last (at most EMPTY_KEPT): what an assert may be about."""
    browser: str = ''
    """A website in the phone's browser (`android.browser`), not an app: its package."""
    web: List[Any] = field(default_factory=list)
    """The app's WebViews the case attached to (android_webview), in order: Selenium drivers."""
    missed_web: List[Dict[str, Any]] = field(default_factory=list)
    """Lookups in those WebViews that found nothing, latest last (at most EMPTY_KEPT)."""


def current() -> Optional[Session]:
    with _lock:
        return _sessions.get(threading.get_ident())


def active() -> bool:
    return current() is not None


def _shell(device, args: List[str], timeout: float = 30) -> str:
    _out = device.shell(args, timeout=timeout)
    return str(getattr(_out, 'output', _out) or '')


def _device_time(device) -> str:
    """
    The device's clock as logcat -T reads it, to the millisecond.

    Whole seconds were not enough (CR19): `N.000` opens the window up to a
    second early, and a crash the previous case caused in that second became
    this case's -- a product defect, high confidence, on an innocent case.
    The fraction is cut, not rounded: a window opened a few microseconds
    early cannot reach the previous case, one opened late could miss a crash
    on launch. A device whose `date` has no %N (it prints it back) falls back
    to whole seconds.
    """
    try:
        _t = _shell(device, ['date', '+%s.%N']).strip()
        _m = re.fullmatch(r'(\d+)\.(\d{3})\d*', _t)
        if _m:
            return '{}.{}'.format(_m.group(1), _m.group(2))
        return '{}.000'.format(int(_t.split('.', 1)[0]))
    except Exception:  # noqa: BLE001 -- no device time: the log is read without a start
        return ''


def _pids(device, package: str) -> List[str]:
    if not package:
        return []
    try:
        return _shell(device, ['pidof', package]).split()
    except Exception:  # noqa: BLE001
        return []


def begin(device, serial: str, package: str, nodeid: str, browser: str = '') -> Session:
    _s = Session(device=device, serial=serial, package=package, nodeid=nodeid, browser=browser,
                 since=_device_time(device),
                 pids=_pids(device, package))
    with _lock:
        _sessions[threading.get_ident()] = _s
    return _s


def end() -> None:
    with _lock:
        _sessions.pop(threading.get_ident(), None)


# -- what the device log says ------------------------------------------------------------------

_FATAL = re.compile(r'FATAL EXCEPTION')
_PROCESS = re.compile(r'Process: (?P<package>[\w.:]+)')
_ANR = re.compile(r'ANR in (?P<package>[\w.:]+)')


def app_events(log: str, package: str) -> List[Dict[str, str]]:
    """
    Crashes and ANRs of `package` in a device log (logcat -v threadtime):
    {'kind': crash|anr, 'package', 'detail'} -- the exception, or the reason.
    Another app's crash is not this case's evidence.
    """
    _lines = (log or '').splitlines()
    _out = []
    for _i, _line in enumerate(_lines):
        if _FATAL.search(_line):
            _block = _lines[_i + 1:_i + 6]
            _process = next((_PROCESS.search(_l) for _l in _block if _PROCESS.search(_l)), None)
            if _process is None or _process.group('package').split(':')[0] != package:
                continue
            _after = _block[next(_j for _j, _l in enumerate(_block) if _PROCESS.search(_l)) + 1:]
            _detail = next((_message(_l) for _l in _after if _message(_l)), '')
            _out.append({'kind': CRASH, 'package': package, 'detail': _detail})
        _anr = _ANR.search(_line)
        if _anr and _anr.group('package').split(':')[0] == package:
            _reason = next((_message(_l) for _l in _lines[_i + 1:_i + 4] if 'Reason:' in _l), '')
            _out.append({'kind': ANR, 'package': package, 'detail': _reason.split('Reason:', 1)[-1].strip()})
    return _out


def _message(line: str) -> str:
    """The message part of a threadtime line: after 'TAG: '."""
    _m = re.match(r'^\S+\s+\S+\s+\d+\s+\d+\s+[VDIWEF]\s+[^:]*:\s?(?P<msg>.*)$', line)
    return (_m.group('msg') if _m else line).strip()


def relevant(log: str, package: str, pids: List[str]) -> str:
    """
    The app's own lines, and every crash and ANR line, of a threadtime log:
    at most LOG_LINES, in their order. Crash and ANR lines are kept first (the
    earliest, if there are more: the first crash is the cause); the room left
    goes to the latest of the others. Keeping just the last LOG_LINES lost
    the FATAL EXCEPTION on CI: after `am crash` the restarted app and the
    system's notes about it filled the window.
    """
    _keep = []
    for _line in (log or '').splitlines():
        _parts = _line.split()
        _pid = _parts[2] if len(_parts) > 2 else ''
        if (_pid and _pid in pids) or 'AndroidRuntime' in _line or (package and package in _line) \
                or 'ANR in' in _line:
            _keep.append(_line)
    _crash = [_i for _i, _l in enumerate(_keep) if 'AndroidRuntime' in _l or 'ANR in' in _l][:LOG_LINES]
    _room = LOG_LINES - len(_crash)
    _crash_set = set(_crash)
    _others = [_i for _i in range(len(_keep)) if _i not in _crash_set]
    _chosen = _crash_set | set(_others[len(_others) - _room:] if _room > 0 else [])
    return '\n'.join(_keep[_i] for _i in sorted(_chosen))


# -- the widget tree -----------------------------------------------------------------------------

def _names(selector: Dict[str, Any]) -> List[str]:
    """What a uiautomator2 selector calls the widget: its text, description or resource id (and the id's name)."""
    _out = []
    for _k in NAME_KEYS:
        _v = selector.get(_k) if isinstance(selector, dict) else None
        if isinstance(_v, str) and _v.strip():
            _out.append(_v.strip())
            if _k == 'resourceId' and ':id/' in _v:
                _out.append(_v.split(':id/', 1)[1])
    return _out


def _xpath_names(xpath: str) -> List[str]:
    """Quoted values in an XPath -- //*[@text="登录"] -- the names it looks for."""
    return [_v for _q in re.findall(r'"([^"]+)"|\'([^\']+)\'', xpath or '') for _v in _q if _v]


def same_name(hierarchy_xml: str, names: List[str]) -> List[Dict[str, str]]:
    """Widgets of the tree whose text, content-desc, resource-id (or the id's name) is one of `names`."""
    if not names or not hierarchy_xml:
        return []
    # bandit B405: the tree comes from the uiautomator server on the device under test, not from a user
    import xml.etree.ElementTree as ET  # nosec B405
    try:
        # bandit B314: expat resolves no external entities, and Python's expat limits entity expansion
        _root = ET.fromstring(hierarchy_xml)  # nosec B314
    except ET.ParseError:
        return []
    _wanted = {_n.lower() for _n in names}
    _found = []
    for _node in _root.iter('node'):
        _rid = _node.get('resource-id') or ''
        for _attr, _value in (('text', _node.get('text') or ''), ('content-desc', _node.get('content-desc') or ''),
                              ('resource-id', _rid), ('resource-id', _rid.split(':id/', 1)[-1] if _rid else '')):
            if _value and _value.lower() in _wanted:
                _found.append({'role': (_node.get('class') or '').rsplit('.', 1)[-1], 'name': _value,
                               'attribute': _attr})
                break
    return _found


def diagnose(selector_text: str, names: List[str], hierarchy_xml: Optional[str]) -> Dict[str, Any]:
    """
    A selector found nothing: a widget of that name on screen (stale selector), or not (unknown).
    `hierarchy_xml` None: the tree could not be dumped -- unknown and unchecked, not "no such widget" (CR30).
    """
    _entry: Dict[str, Any] = {'selector': selector_text, 'platform': PLATFORM, 'names': list(names)}
    if hierarchy_xml is None:
        _entry.update(verdict=UNKNOWN, unchecked=True)
        return _entry
    _found = same_name(hierarchy_xml, names)
    if _found:
        _entry.update(verdict=STALE, identity={'role': _found[0]['role'], 'name': _found[0]['name']},
                      found=len(_found))
    else:
        _entry['verdict'] = UNKNOWN
    return _entry


def _record_not_found(selector_text: str, names: List[str]) -> None:
    from ipandora.core.evidence import recorder
    _evidence, _session = recorder.current(), current()
    if _evidence is None or _session is None:
        return
    try:
        _xml = _session.device.dump_hierarchy()
    except Exception:  # noqa: BLE001 -- the diagnosis must never replace the real failure
        _xml = None
    _evidence.locator_failures.append(diagnose(selector_text, names, _xml))


def _record_empty(selector_text: str, names: List[str]) -> None:
    """
    A lookup that found nothing without raising -- `d(...).exists`, `d(...).wait()`
    false. Not a failure: a test may look for an optional dialog. Remembered
    in case an assert is about it (asserted_lookup()).
    """
    _session = current()
    if _session is None or not names:
        return
    _session.empty.append({'selector': selector_text, 'names': list(names)})
    del _session.empty[:-EMPTY_KEPT]


def asserted_lookup(session: Session, failure: str) -> Optional[Dict[str, Any]]:
    """
    The latest empty lookup a failed assert is about: one of its names,
    quoted, in the assertion's text -- pytest spells the call out
    (`where ... = <Device>(text='欢迎')`) and the statement is part of it.
    Quoted, so a name like OK does not match any message holding the word.
    """
    for _e in reversed(session.empty if session else []):
        if any("'{}'".format(_n) in (failure or '') or '"{}"'.format(_n) in (failure or '') for _n in _e['names']):
            return _e
    return None


# -- the app's WebView (H5) ------------------------------------------------------------------------

def web_names(by: Any, value: Any) -> List[str]:
    """What a Selenium locator in a page calls the element: an id or name, a link text, an attribute value."""
    from ipandora.core.webpage import css_names
    _by, _value = str(by or ''), value if isinstance(value, str) else ''
    if not _value.strip():
        return []
    if _by in ('id', 'name', 'link text', 'partial link text'):
        return [_value.strip()]
    if _by == 'css selector':
        return css_names(_value)
    if _by == 'xpath':
        return [_v for _q in re.findall(r'"([^"]+)"|\'([^\']+)\'', _value) for _v in _q if _v]
    return []


def _record_web_missed(view: Any, by: Any, value: Any) -> None:
    """A lookup in an attached WebView that found nothing. The same lookup again -- a wait polling it -- replaces it."""
    _s = current()
    if _s is None:
        return
    _selector = '{}={}'.format(by, value)
    if _s.missed_web and _s.missed_web[-1]['selector'] == _selector:
        _s.missed_web.pop()
    _s.missed_web.append({'selector': _selector, 'names': web_names(by, value),
                          'view': next((_i for _i, _v in enumerate(_s.web) if _v is view), -1)})
    del _s.missed_web[:-EMPTY_KEPT]


_WEBVIEW_CLASS = None


def webview_class():
    """
    Selenium's Chrome driver, for the app's WebView: its lookups that find
    nothing are remembered for the verdict. A subclass, so a test's other
    Selenium drivers -- a desktop browser -- are not touched.
    """
    global _WEBVIEW_CLASS
    if _WEBVIEW_CLASS is None:
        from selenium.common.exceptions import NoSuchElementException
        from selenium.webdriver import Chrome
        from selenium.webdriver.common.by import By

        class WebView(Chrome):
            def find_element(self, by=By.ID, value=None):
                try:
                    return super().find_element(by, value)
                except NoSuchElementException:
                    _record_web_missed(self, by, value)
                    raise

            def find_elements(self, by=By.ID, value=None):
                _found = super().find_elements(by, value)
                if not _found:
                    _record_web_missed(self, by, value)
                return _found
        _WEBVIEW_CLASS = WebView
    return _WEBVIEW_CLASS


def webview_options(package: str, serial: str = '', process: str = '', browser: bool = False):
    """
    chromedriver's options for the WebView of `package`, already running on
    `serial`, with its console kept. `browser`: `package` is the phone's
    browser, which chromedriver starts afresh -- its data cleared, as
    chromedriver does unless told to keep it: each case starts with no cookies.
    """
    from selenium.webdriver.chrome.options import Options
    _o = Options()
    _o.add_experimental_option('androidPackage', package)
    if not browser:
        _o.add_experimental_option('androidUseRunningApp', True)
    if serial:
        _o.add_experimental_option('androidDeviceSerial', serial)
    if process:
        _o.add_experimental_option('androidProcess', process)
    _o.set_capability('goog:loggingPrefs', {'browser': 'ALL'})
    return _o


def _connect(chromedriver: str, options):
    """A session of the given chromedriver -- named, so Selenium never downloads one -- on the WebView."""
    from selenium.webdriver.chrome.service import Service
    return webview_class()(service=Service(executable_path=chromedriver), options=options)


def attach_webview(session: Session, chromedriver: str, timeout: float = WEBVIEW_TIMEOUT, process: str = ''):
    """
    Attach to the WebView of the session's app, waiting up to `timeout`
    seconds for one to come up: the screen that shows it may still be
    opening. The driver is the case's: evidence is taken from it, and it is
    quit when the case ends.
    """
    from selenium.common.exceptions import NoSuchDriverException, WebDriverException
    if not session.package and not session.browser:
        raise ValueError('android_webview needs `android.package` (the app whose WebView to attach to) '
                         'or `android.browser`')
    _deadline = time.monotonic() + timeout
    while True:
        try:
            _driver = _connect(chromedriver, webview_options(session.browser or session.package, session.serial,
                                                             process, browser=bool(session.browser)))
            break
        except NoSuchDriverException as exc:
            raise RuntimeError('chromedriver {} could not be started: {}'.format(chromedriver, exc)) from None
        except WebDriverException as exc:
            # a chromedriver of another version than the WebView will never attach: say so now, rather than
            # wait out the timeout on every case and point at the screen (CR32)
            if MISMATCH.search(str(getattr(exc, 'msg', '') or exc)):
                raise RuntimeError('chromedriver {} does not match the WebView on the device -- take the chromedriver '
                                   'of the WebView\'s major version (docs/guide/android.md): {}'.format(
                                       chromedriver, str(getattr(exc, 'msg', '') or exc).strip()[:300])) from None
            if time.monotonic() >= _deadline:
                raise RuntimeError('no WebView of {} to attach to in {:g}s (is it on screen, and debuggable?): {}'.format(
                    session.package, timeout, str(getattr(exc, 'msg', '') or exc).strip()[:300])) from None
            time.sleep(1)
    session.web.append(_driver)
    return _driver


def diagnose_web(selector_text: str, names: List[str], page: Optional[str], browser: bool = False) -> Dict[str, Any]:
    """
    A lookup in a WebView found nothing: an element of that name in its HTML (stale), or not (unknown).
    `browser`: the page is a website in the phone's browser, and the verdict names the website.
    """
    from ipandora.core.webpage import same_name_html
    _entry: Dict[str, Any] = {'selector': selector_text, 'platform': PLATFORM, 'names': list(names), 'context': 'web'}
    if browser:
        _entry['browser'] = True
    if page is None:
        _entry.update(verdict=UNKNOWN, unchecked=True)
        return _entry
    _found = same_name_html(page, names)
    if _found:
        _entry.update(verdict=STALE, identity={'role': _found[0]['role'], 'name': _found[0]['name']},
                      found=len(_found))
    else:
        _entry['verdict'] = UNKNOWN
    return _entry


def asserted_web_lookup(session: Session, failure: str) -> Optional[Dict[str, Any]]:
    """The latest lookup in a WebView that found nothing and that a failed assert names, quoted."""
    for _e in reversed(session.missed_web if session else []):
        if any("'{}'".format(_n) in (failure or '') or '"{}"'.format(_n) in (failure or '') for _n in _e['names']):
            return _e
    return None


def _keep_webviews(session: Session, base: str, out: List[Dict[str, Any]]) -> List[Optional[str]]:
    """Each attached WebView's HTML and console, as artifacts; the HTML of each, None where it could not be read."""
    from ipandora.core.evidence.limits import bounded
    from ipandora.core.report.redact import redact_text
    from ipandora.core.webpage import console_text
    _pages: List[Optional[str]] = []
    for _i, _view in enumerate(session.web):
        _group = 'webview-{}'.format(_i + 1) if len(session.web) > 1 else 'webview'
        # chromedriver's client waits without a limit: a WebView that stopped answering held the run in the
        # failure hook for ever (decision 34 §A2)
        with bounded(_view) as _bound:
            _pages.append(_keep_webview(_view, _group, base, out, redact_text, console_text))
        if _bound.exhausted:
            _log.warning('evidence of %s is incomplete: chromedriver gave %s', _group, _bound.reason)
    return _pages


def _keep_webview(view, group: str, base: str, out: List[Dict[str, Any]], redact_text, console_text) -> Optional[str]:
    """One WebView's HTML and console, as artifacts; its HTML, None where it could not be read."""
    _page = None
    try:
        _page = view.page_source or ''
        with open('{}-{}.html'.format(base, group), 'w', encoding='utf-8') as _f:
            _f.write(_page)
        out.append({'kind': 'webview', 'path': os.path.abspath('{}-{}.html'.format(base, group)), 'group': group})
    except Exception as exc:  # noqa: BLE001 -- evidence must never break the run
        _log.debug('no page of %s: %s', group, exc)
        _page = None
    try:
        _console = redact_text(console_text(view.get_log('browser') or []))
        if _console:
            with open('{}-{}.console.log'.format(base, group), 'w', encoding='utf-8') as _f:
                _f.write(_console + '\n')
            out.append({'kind': 'console-log', 'path': os.path.abspath('{}-{}.console.log'.format(base, group)),
                        'group': group, 'text': _console})
    except Exception as exc:  # noqa: BLE001
        _log.debug('no console of %s: %s', group, exc)
    return _page


# -- patching uiautomator2 for the run ---------------------------------------------------------------

_originals: List[tuple] = []


def install() -> bool:
    """Diagnose every selector that finds nothing, for this run. False without uiautomator2."""
    if not available() or _originals:
        return bool(_originals)
    from uiautomator2 import _selector, xpath
    from uiautomator2.exceptions import UiObjectNotFoundError, XPathElementNotFoundError

    _must_wait = _selector.UiObject.must_wait

    def must_wait(self, exists=True, timeout=None):
        try:
            return _must_wait(self, exists, timeout)
        except UiObjectNotFoundError:
            if exists:
                _record_not_found(str(self.selector), _names(self.selector))
            raise
    _patch(_selector.UiObject, 'must_wait', _must_wait, must_wait)

    # CR19: `assert d(text=...).exists` failing was a plain assert -- a product
    # defect, even when the selector was stale. Empty lookups are remembered,
    # and keep_evidence() diagnoses the one the failed assert names.
    _wait = _selector.UiObject.wait

    def wait(self, exists=True, timeout=None):
        _found = _wait(self, exists, timeout)
        if exists and not _found:
            _record_empty(str(self.selector), _names(self.selector))
        return _found
    _patch(_selector.UiObject, 'wait', _wait, wait)

    from uiautomator2 import utils
    _nonzero = utils.Exists.__nonzero__

    def __nonzero__(self):
        _found = _nonzero(self)
        if not _found:
            _record_empty(str(self.uiobject.selector), _names(self.uiobject.selector))
        return _found
    _patch(utils.Exists, '__nonzero__', _nonzero, __nonzero__)

    _cls = getattr(xpath, 'DeviceXPathSelector', None) or getattr(xpath, 'XPathSelector')
    _get = _cls.get

    def get(self, timeout=None):
        try:
            return _get(self, timeout)
        except XPathElementNotFoundError:
            _x = str(getattr(self, '_base_xpath', '') or self)
            _record_not_found(_x, _xpath_names(_x))
            raise
    _patch(_cls, 'get', _get, get)
    return True


def _patch(cls, name, original, replacement) -> None:
    setattr(cls, name, replacement)
    _originals.append((cls, name, original))


def uninstall() -> None:
    while _originals:
        _cls, _name, _original = _originals.pop()
        setattr(_cls, _name, _original)


# -- evidence of a failure -------------------------------------------------------------------------

class _u2_limited:
    """
    Within it, one request to the device's UiAutomator service waits at most `seconds`, whichever uiautomator2 it is.

    Three things keep it waiting longer. Its default, `uiautomator2.base.HTTP_TIMEOUT`, 300 s, read when a request is
    made. The connection: before 3.9 it is made by adbutils with adbutils' own 600 s, and the request's is dropped, so
    lowering the default alone changed nothing (CR102). And since then a request that timed out restarts the service
    and is sent again. All are put back after. Evidence is taken between cases on this thread; a case on another
    thread of this process would get the lower limit meanwhile, never a higher one.
    """

    def __init__(self, device, seconds: float):
        self.device = device
        self.seconds = seconds
        self._before = None
        self._put = []                  # type: List[tuple]

    def __enter__(self):
        try:
            from uiautomator2 import base
        except ImportError:
            return self
        self._before = base.HTTP_TIMEOUT
        base.HTTP_TIMEOUT = min(self._before, self.seconds)
        _adb = getattr(self.device, '_dev', None)
        _connect = getattr(_adb, 'create_connection', None)
        if callable(_connect):
            def create_connection(*args, **kwargs):
                _sock = _connect(*args, **kwargs)
                _now = _sock.gettimeout()
                _sock.settimeout(self.seconds if _now is None else min(_now, self.seconds))
                return _sock
            self._replace(_adb, 'create_connection', create_connection)
        _stop = getattr(self.device, 'stop_uiautomator', None)
        if callable(_stop):
            def stop_uiautomator(*args, **kwargs):
                from ipandora.core.evidence.limits import _timed_out
                _why = sys.exc_info()[1]
                if _why is not None and _timed_out(_why):
                    raise _why          # called to restart a service that did not answer: once is enough to know
                return _stop(*args, **kwargs)
            self._replace(self.device, 'stop_uiautomator', stop_uiautomator)
        return self

    def _replace(self, owner, name: str, by) -> None:
        _own = getattr(owner, '__dict__', {})
        self._put.append((owner, name, name in _own, _own.get(name)))
        setattr(owner, name, by)

    def __exit__(self, *exc):
        while self._put:
            _owner, _name, _had, _value = self._put.pop()
            if _had:
                setattr(_owner, _name, _value)
            else:
                delattr(_owner, _name)
        if self._before is not None:
            from uiautomator2 import base
            base.HTTP_TIMEOUT = self._before
        return False


def _artifacts_dir() -> str:
    from ipandora.core.assertion.visual import ARTIFACTS_VAR
    _dir = os.environ.get(ARTIFACTS_VAR) or os.path.join(tempfile.gettempdir(), 'ipandora-android')
    os.makedirs(_dir, exist_ok=True)
    return _dir


def _slug(text: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', text)[-100:]


def keep_evidence(nodeid: str, failure: str = '', lookup_failed: bool = False) -> List[Dict[str, Any]]:
    """
    The screenshot, widget tree and device log of the case failing on this
    thread, as its artifacts; the app's crashes and ANRs as its app events.
    Each piece is taken on its own: a device that cannot screenshot still
    gives its log. `failure` is the text of a failed assert: when it names a
    lookup that came back empty, that lookup is diagnosed against this
    widget tree, as a failed click is. Each attached WebView adds its HTML
    and console; a lookup in one that found nothing -- the one a failed
    assert names, or the latest when the case failed on a Selenium lookup or
    wait (`lookup_failed`) -- is diagnosed against that WebView's HTML.
    """
    from ipandora.core.evidence import recorder
    from ipandora.core.report.redact import redact_text
    _s = current()
    if _s is None:
        return []
    from ipandora.core.evidence.limits import EVIDENCE_TIMEOUT, _timed_out
    _base = os.path.join(_artifacts_dir(), '{}-{}'.format(_slug(nodeid), int(time.time() * 1000)))
    _out = []
    _xml = None
    _unanswered = ''
    # uiautomator2 waits up to ten minutes for each request: a device whose UiAutomator service stopped answering
    # held a failing case as long in this hook, and the next one again (CR82, CR102). Each request here
    # waits EVIDENCE_TIMEOUT; one that gets no answer stops the next. The log is read over adb, not from
    # the service, so it is still taken.
    with _u2_limited(_s.device, EVIDENCE_TIMEOUT):
        try:
            _s.device.screenshot(_base + '.png')
            _out.append({'kind': 'screenshot', 'path': os.path.abspath(_base + '.png'), 'group': _s.serial})
        except Exception as exc:  # noqa: BLE001 -- evidence must never break the run
            _log.debug('no screenshot of %s: %s', nodeid, exc)
            _unanswered = 'takeScreenshot' if _timed_out(exc) else ''
        if not _unanswered:
            try:
                _xml = _s.device.dump_hierarchy()
                with open(_base + '.xml', 'w', encoding='utf-8') as _f:
                    _f.write(_xml)
                _out.append({'kind': 'hierarchy', 'path': os.path.abspath(_base + '.xml'), 'group': _s.serial})
            except Exception as exc:  # noqa: BLE001
                _log.debug('no widget tree of %s: %s', nodeid, exc)
                _unanswered = 'dumpWindowHierarchy' if _timed_out(exc) else ''
    if _unanswered:
        _log.warning('evidence of %s is incomplete: the UiAutomator service gave no answer in %g s to %s',
                     nodeid, EVIDENCE_TIMEOUT, _unanswered)
    _lookup = asserted_lookup(_s, failure)
    _evidence = recorder.current()
    if _lookup is not None and _evidence is not None:
        _evidence.locator_failures.append(dict(diagnose(_lookup['selector'], _lookup['names'], _xml), asserted=True))
    _pages = _keep_webviews(_s, _base, _out) if _s.web else []
    _web = asserted_web_lookup(_s, failure) if failure else None
    _asserted_web = _web is not None
    if _web is None and lookup_failed and _s.missed_web:
        _web = _s.missed_web[-1]
    if _web is not None and _evidence is not None:
        _view = _web.get('view', -1)
        _page = _pages[_view] if 0 <= _view < len(_pages) else None
        _evidence.locator_failures.append(dict(diagnose_web(_web['selector'], _web['names'], _page,
                                                            browser=bool(_s.browser)), asserted=_asserted_web))
    _events = []
    try:
        _logcat = _shell(_s.device, ['logcat', '-d', '-v', 'threadtime', '-b', 'main,system,crash']
                         + (['-T', _s.since] if _s.since else []), timeout=60)
        _events = app_events(_logcat, _s.package)
        _text = redact_text(relevant(_logcat, _s.package, _s.pids + _pids(_s.device, _s.package)))
        if _text:
            with open(_base + '.log', 'w', encoding='utf-8') as _f:
                _f.write(_text + '\n')
            _out.append({'kind': 'device-log', 'path': os.path.abspath(_base + '.log'), 'group': _s.package or _s.serial,
                         'text': _text})
    except Exception as exc:  # noqa: BLE001
        _log.debug('no device log of %s: %s', nodeid, exc)
    for _entry in _out:
        recorder.add_artifact(_entry)
    for _event in _events:
        recorder.add_app_event(_event)
    return _out


# -- fixtures --------------------------------------------------------------------------------------

class Fixtures:
    """Registered as a pytest plugin when uiautomator2 is installed (core/runner/plugin.py)."""

    # a class method: pytest 10 refuses a session's fixture bound to an instance, and 9.2 warns of it
    @pytest.fixture(scope='session')
    @classmethod
    def android_device(cls, request):
        """The uiautomator2 Device of `android.serial` (or $ANDROID_SERIAL), the app installed once."""
        import uiautomator2
        _s = settings()
        _serial = str(_s.get('serial') or os.environ.get('ANDROID_SERIAL') or '') or None
        _device = uiautomator2.connect(_serial)
        _app = _s.get('app_path')
        if _app:
            _path = _app if os.path.isabs(str(_app)) else os.path.join(str(request.config.rootpath), str(_app))
            if not os.path.isfile(_path):
                raise FileNotFoundError('android.app_path: no such file {}'.format(_path))
            _device.app_install(_path)
        return _device

    @pytest.fixture
    def android(self, android_device, request):
        """The device for this case, held for it alone, its app started (and its data cleared with clear_data)."""
        from ipandora.core.runner import plugin
        _s = settings()
        _package = str(_s.get('package') or '')
        # a website (`android.browser`): no app to start or stop; android_webview starts the browser
        _browser = BROWSERS.get(str(_s.get('browser') or ''), '')
        _serial = str(getattr(android_device, 'serial', '') or _s.get('serial') or 'default')
        _held = plugin.ResourceLock(plugin.lock_path('device:{}'.format(_serial)))
        _timeout = float(os.environ.get(plugin.RESOURCE_TIMEOUT_VAR) or plugin.DEFAULT_RESOURCE_TIMEOUT)
        if not _held.acquire(_timeout):
            pytest.fail('{} {!r} after {:g}s: another case or another run on this machine still holds it'.format(
                plugin.RESOURCE_WAIT_MARKER, 'device:{}'.format(_serial), _timeout), pytrace=False)
        try:
            # the log window opens before the app starts: a crash on launch is this case's
            _session = begin(android_device, _serial, _package, request.node.nodeid, browser=_browser)
            if _package:
                if _s.get('clear_data'):
                    android_device.app_clear(_package)
                android_device.app_start(_package, stop=True)
                _session.pids = _pids(android_device, _package)
            yield android_device
        finally:
            end()
            try:
                if _package and not _s.get('keep_app'):
                    android_device.app_stop(_package)
            finally:
                _held.release()

    @pytest.fixture
    def android_webview(self, android, request):
        """
        A function attaching Selenium's Chrome driver to the WebView of the app
        on screen: `web = android_webview()`, then Selenium as it is. Waits up to
        `timeout` seconds for the WebView; `process` names the app's process
        when the WebView is not in the main one. With `android.browser`, it
        starts the phone's browser afresh instead. Every driver is quit when
        the case ends.
        """
        _s = settings()
        _session = current()
        _path = str(_s.get('chromedriver') or os.environ.get('CHROMEDRIVER') or '')
        if _path and not os.path.isabs(_path):
            _path = os.path.join(str(request.config.rootpath), _path)

        def attach(timeout: float = WEBVIEW_TIMEOUT, process: str = ''):
            if not _path:
                raise ValueError('android_webview needs `android.chromedriver` (or $CHROMEDRIVER): the chromedriver '
                                 'matching the WebView version on the device -- see docs/guide/android.md')
            if not os.path.isfile(_path):
                raise FileNotFoundError('android.chromedriver: no such file {}'.format(_path))
            return attach_webview(_session, _path, timeout, process)
        try:
            yield attach
        finally:
            for _view in reversed(_session.web if _session else []):
                try:
                    _view.quit()
                except Exception as exc:  # noqa: BLE001 -- the WebView may be gone with the app
                    _log.debug('could not end the WebView session: %s', exc)
            if _session is not None:
                del _session.web[:]


__all__ = ['Fixtures', 'Session', 'app_events', 'diagnose', 'same_name', 'relevant', 'keep_evidence', 'install',
           'uninstall', 'asserted_lookup', 'available', 'settings', 'active', 'current', 'begin', 'end', 'STALE', 'UNKNOWN', 'CRASH',
           'ANR', 'PLATFORM', 'KEYS', 'web_names', 'webview_class', 'webview_options', 'attach_webview', 'diagnose_web',
           'asserted_web_lookup', 'BROWSERS']
