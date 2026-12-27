# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : web.py
@Time  : 2026-11-05

Playwright, as it is -- plus the two things a verdict layer needs from it.

"Integrate, don't wrap": tests use Playwright and pytest-playwright directly,
`page`, `expect`, `--browser`, `--headed` and all. Nothing here is an API to
learn. It is installed into every process that runs cases (runner/plugin.py)
and patches Playwright's classes for the duration of a run, so it works
however a test imported them.

1. **expect() is a judgement.** `expect(locator).to_have_text('100.50')` is not
   an `assert` statement, so the assertion-pass hook never sees it, and a test
   written only with expect -- which is how Playwright tests are written --
   read as unverified. Each expect that holds is recorded as a Check, and one
   that fails as a failed Check with Playwright's own message.

2. **A selector that finds nothing is not automatically the test's fault.**
   It may be stale (the page changed its markup, the button is still there)
   or the element may really be gone (a regression). Calling every such
   failure "test problem" is exactly how a self-healing tool hides a removed
   button. The difference is checked deterministically: each locator a passing
   case used is remembered by what it pointed at -- role and accessible name,
   from Playwright's aria snapshot. When it later finds nothing, the page is
   searched for an element with that role and name. Found: the selector is
   stale, the product is fine. Not found: "待确认" -- possibly a defect, with
   the screenshot. Never remembered: also "待确认". When unsure, this never
   leans towards "not the product's problem".

The screenshot and trace of a failure are pytest-playwright's own
(`--screenshot only-on-failure`, `--tracing retain-on-failure`, which run()
turns on); the collector picks them up from the report.

PYTEST_DONT_REWRITE
"""
import json
import os
import re
from contextlib import contextmanager
from typing import Any, Dict, Optional

import pytest

from ipandora.core.assertion.check import Check, Source
from ipandora.core.evidence import recorder

MEMORY_VAR = 'IPANDORA_LOCATOR_MEMORY'
"""Where remembered locators live; run() sets it for every process."""

STALE = 'stale_selector'
MISSING = 'missing'
UNKNOWN = 'unknown'

# Locator methods that resolve the locator to an element: these are where a
# selector either finds what it means or does not.
ACTIONS = ('click', 'dblclick', 'tap', 'hover', 'focus', 'fill', 'clear', 'press',
           'press_sequentially', 'type', 'check', 'uncheck', 'set_checked',
           'select_option', 'set_input_files', 'inner_text', 'text_content',
           'inner_html', 'input_value', 'get_attribute', 'wait_for',
           'scroll_into_view_if_needed', 'drag_to')

# kwargs that change how long to wait, not what is judged
_NOT_PART_OF_THE_CLAIM = ('timeout',)

# `- heading "价格" [level=2]`, `- checkbox "同意" [checked]`: attributes
# follow the name. Without them in the pattern, such lines matched nothing and
# those elements were never remembered.
_ARIA = re.compile(r'^- (?P<role>[\w-]+)(?: "(?P<name>(?:[^"\\]|\\.)*)")?(?: \[[^\]]*\])*'
                   r'(?::\s*(?P<text>.*))?$')

_ORIGINALS = {}
_MEMORY = {'path': None, 'data': None}


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


# -- install / uninstall ------------------------------------------------------

def install() -> bool:
    """Patch Playwright's assertion and locator classes. False if Playwright is absent."""
    if _ORIGINALS:
        return True
    if not available():
        return False
    from playwright.sync_api import (APIResponseAssertions, Expect, Locator,
                                     LocatorAssertions, PageAssertions)
    _patch(Expect, '__call__', _keeping_actual(Expect.__call__))
    for _cls in (LocatorAssertions, PageAssertions, APIResponseAssertions):
        for _name in dir(_cls):
            if _name.startswith(('to_', 'not_to_')) and callable(getattr(_cls, _name)):
                _patch(_cls, _name, _judged(getattr(_cls, _name), _name))
    for _name in ACTIONS:
        if hasattr(Locator, _name):
            _patch(Locator, _name, _remembered(getattr(Locator, _name), _name))
    return True


def uninstall() -> None:
    for (_cls, _name), _original in _ORIGINALS.items():
        setattr(_cls, _name, _original)
    _ORIGINALS.clear()
    _MEMORY.update(path=None, data=None)


def _patch(cls, name, replacement):
    _ORIGINALS[(cls, name)] = getattr(cls, name)
    replacement.__wrapped__ = _ORIGINALS[(cls, name)]
    replacement.__doc__ = _ORIGINALS[(cls, name)].__doc__
    setattr(cls, name, replacement)


# -- 1. expect() as a judgement ------------------------------------------------

_ACTUAL = '_ipandora_actual'


def _keeping_actual(original):
    """expect(x) hands back an assertions object; keep the public x on it."""
    def _wrapper(self, actual, *args, **kwargs):
        _assertions = original(self, actual, *args, **kwargs)
        try:
            setattr(_assertions, _ACTUAL, actual)
        except AttributeError:
            pass
        return _assertions
    return _wrapper


def _target(assertions) -> str:
    _kind = type(assertions).__name__
    if _kind == 'LocatorAssertions':
        return 'locator({!r})'.format(selector_of(getattr(assertions, _ACTUAL, None)) or '?')
    if _kind == 'PageAssertions':
        return 'page'
    # Which response: two `expect(r).to_be_ok()` in one case produced the same
    # claim, and the inventory, which compares claims as a set, saw one.
    # The path, not the full URL: a query string often carries an id or a
    # timestamp that differs every run.
    _url = getattr(getattr(assertions, _ACTUAL, None), 'url', '') or ''
    if not isinstance(_url, str) or not _url:
        return 'response'
    from urllib.parse import urlsplit
    return 'response({})'.format(urlsplit(_url).path or '/')


def _shown(value) -> str:
    _pattern = getattr(value, 'pattern', None)
    if isinstance(_pattern, str):
        return '/{}/'.format(_pattern)
    return repr(value)


def claim_for(target: str, method: str, args, kwargs) -> str:
    """`expect locator('#amount') to_have_text '100.50'` -- stable across runs."""
    _parts = ['expect', target, method] + [_shown(_a) for _a in args]
    _parts += ['{}={}'.format(_k, _shown(_v)) for _k, _v in sorted(kwargs.items())
               if _k not in _NOT_PART_OF_THE_CLAIM]
    return ' '.join(_parts)


def _judged(original, method: str):
    def _wrapper(self, *args, **kwargs):
        _claim = claim_for(_target(self), method, args, kwargs)
        try:
            _result = original(self, *args, **kwargs)
        except AssertionError as exc:
            _lines = [_l.strip() for _l in str(exc).splitlines() if _l.strip()]
            recorder.add_checks([Check(name=_claim, ok=False, expr=' / '.join(_lines[:3]),
                                       src=Source.ASSERT, claim=_claim)])
            _locator = getattr(self, _ACTUAL, None)
            if type(self).__name__ == 'LocatorAssertions' and not method.startswith('not_'):
                _diagnose(_locator, method)
            raise
        recorder.add_checks([Check(name=_claim, ok=True, expr=_claim, src=Source.ASSERT,
                                   claim=_claim)])
        if type(self).__name__ == 'LocatorAssertions':
            _note(getattr(self, _ACTUAL, None))
        return _result
    return _wrapper


# -- 2. what a locator pointed at -----------------------------------------------

def _remembered(original, method: str):
    def _wrapper(self, *args, **kwargs):
        _note(self)            # before: a click that navigates leaves nothing to look at after
        try:
            _result = original(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001 -- re-raised; only Playwright errors are diagnosed
            if _is_playwright_error(exc):
                _diagnose(self, method)
            raise
        _note(self)
        return _result
    return _wrapper


def _is_playwright_error(exc) -> bool:
    try:
        from playwright.sync_api import Error
    except ImportError:
        return False
    return isinstance(exc, Error)


def selector_of(locator) -> str:
    return getattr(getattr(locator, '_impl_obj', None), '_selector', '') or ''


COUNT_TIMEOUT = 2000
"""Milliseconds a look at the page for a locator's elements may take before it is given up."""


def count(locator, timeout: Optional[float] = None) -> int:
    """
    `locator.count()`, given up after `timeout` milliseconds (COUNT_TIMEOUT
    by default) instead of never: TimeoutError.

    Playwright's `count()` takes no time limit, and a page with a JavaScript
    dialog left open (alert / confirm, with a listener that neither accepts
    nor dismisses it) answers nothing: the call waited for ever -- before the
    next action of the case, and in the diagnosis of an action that had just
    failed -- and the run with it, where Playwright alone gives a timeout
    error after 30 seconds (CR38). Playwright has no public call that counts
    without waiting and has a limit, so the limit is put around its own
    coroutine, on its own event loop: `_impl_obj` and `_sync` are private
    names of the synchronous API. Without them this raises rather than falls
    back to the call that can hang; every caller takes that as "not known".
    """
    import asyncio
    _limit = COUNT_TIMEOUT if timeout is None else timeout
    if not _limit > 0:
        raise ValueError('count() needs a time limit of more than 0 ms, not {!r}'.format(timeout))
    return locator._sync(asyncio.wait_for(locator._impl_obj.count(), _limit / 1000.0))


def identity_of(locator) -> Optional[Dict[str, str]]:
    """
    What one element is, in the terms a person would use: its role and
    accessible name (`button "付款"`), from Playwright's aria snapshot.

    None when the locator does not match exactly one element right now --
    counting does not wait for an element, so this does not hold a test up.
    """
    try:
        if count(locator) != 1:
            return None
        _line = locator.aria_snapshot(timeout=1000).splitlines()[0].strip()
    except Exception:  # noqa: BLE001 -- best effort; a missing identity means "待确认" later
        return None
    _m = _ARIA.match(_line)
    if not _m:
        return None
    _role, _name, _text = _m.group('role'), _m.group('name'), (_m.group('text') or '').strip()
    if _role == 'text':
        # `- text: "100.50"` quotes text that would otherwise read as YAML
        _name, _text = _text, ''
        if len(_name) >= 2 and _name[0] == _name[-1] == '"':
            _name = _name[1:-1]
    if not _name:
        return None          # nothing a person would recognise it by
    return {'role': _role, 'name': _name.replace('\\"', '"')}


def _note(locator) -> None:
    _evidence = recorder.current()
    if _evidence is None or locator is None:
        return
    _selector = selector_of(locator)
    if not _selector or _selector in _evidence.locators:
        return
    _identity = identity_of(locator)
    if _identity:
        _evidence.locators[_selector] = _identity


def describe(identity: Dict[str, str]) -> str:
    return '{} "{}"'.format(identity.get('role'), identity.get('name'))


def find(page, identity: Dict[str, str]) -> int:
    """How many elements on the page have this role and accessible name."""
    if identity.get('role') == 'text':
        return count(page.get_by_text(identity['name'], exact=True))
    return count(page.get_by_role(identity['role'], name=identity['name'], exact=True))


def _diagnose(locator, method: str) -> None:
    """
    The selector found nothing: stale, or is the element really gone?

    Runs where the failure happens, while the page is still there to look at.
    """
    _evidence = recorder.current()
    if _evidence is None or locator is None:
        return
    try:
        if count(locator) > 0:
            return           # it is there, just not in the state asked for: not a locator problem
        _selector = selector_of(locator)
        _identity = _evidence.locators.get(_selector) or remembered(_evidence.nodeid, _selector)
        _entry = {'selector': _selector, 'action': method}
        if not _identity:
            _entry['verdict'] = UNKNOWN
        else:
            _found = find(locator.page, _identity)
            _entry.update(verdict=STALE if _found else MISSING, identity=_identity, found=_found)
    except Exception:  # noqa: BLE001 -- the diagnosis must never replace the real failure
        return
    _evidence.locator_failures.append(_entry)


# -- failure evidence: the page as an accessibility snapshot -------------------------
#
# What was on the page when the case failed, as text: headings, links, buttons and
# their states, fields and what is in them, alerts. A screenshot says the same to a
# person; this says it to whoever reads text -- an agent asked to fix the case, a diff
# between two runs -- at a fraction of the size, and without opening the trace
# (docs/design/decisions/21 §4, item 5).

SNAPSHOT_TIMEOUT = 2000
"""Milliseconds to wait for one page's snapshot: a page that hangs costs the failing case this, no more."""

SNAPSHOT_PAGES = 4
SNAPSHOT_FRAMES = 5
"""Pages of a case, and frames of a page, that are kept: the first ones."""

SNAPSHOT_QUOTED = 20000
"""Characters of a snapshot quoted in the report and given to an agent; the file has all of it."""

SENSITIVE_NAMES = (r'pass(word|wd|phrase)?|pwd|secret|token|api[-_]?key|otp|one[-_]?time|cvv|cvc|'
                   r'card[-_ ]?(number|num|no)|cc[-_]?(number|num)|(^|[^a-z])pin([^a-z]|$)')
"""A field is secret by what it is called too: its name, id or autocomplete (lower-cased) has one of these."""

PAGE_FACTS = '''(root, names) => {
    const named = new RegExp(names);
    const secret = Array.from(document.querySelectorAll('input, textarea')).filter(e => e.type === 'password'
        || named.test(((e.getAttribute('name') || '') + ' ' + (e.id || '') + ' '
                       + (e.getAttribute('autocomplete') || '')).toLowerCase()));
    return {title: document.title, secrets: secret.map(e => e.value)};
}'''
"""
A document's title, and the values of its fields that are never kept: a
snapshot gives a field's value as text, a password's too. A field is secret
by type -- and by name, because "show password" makes the field type=text,
and a CVV or a token field never was a password field (CR37).
"""

_FIELD_LINE = re.compile(r'^(?P<head>\s*- (?:textbox|searchbox|combobox|spinbutton)\b.*?: )(?P<value>.+)$')


def _playwright(value) -> str:
    """
    'Browser', 'BrowserContext' or 'Page' for an object of Playwright's synchronous API, '' for
    anything else -- one of the asynchronous API too: its calls give coroutines, which nothing here awaits.
    """
    _type = type(value)
    return _type.__name__ if (getattr(_type, '__module__', '') or '').startswith('playwright.sync_api') else ''


def _blank(page) -> bool:
    """
    A page never given anything to show: at about:blank with an empty body.

    By its address alone, a page filled with `page.set_content()` -- still
    about:blank -- was taken for an empty one, and a case that failed on it
    kept no snapshot (CR76).
    """
    if page.url != 'about:blank':
        return False
    try:
        # asked with a time limit, as everything else is asked of a page here: page.evaluate() waits
        # for ever on a page a dialog is blocking, and the failure hook hung (CR80)
        return not page.locator('html').evaluate(
            '() => !!document.body && document.body.innerHTML.trim().length > 0', timeout=SNAPSHOT_TIMEOUT)
    except Exception:  # noqa: BLE001 -- not answered: kept, and its snapshot says why it could not be read
        return False


def pages_of(funcargs) -> list:
    """
    The open pages of a case, from its fixtures: every page of the browser
    when the case has pytest-playwright's (its contexts live as long as a
    case), otherwise the pages and contexts among its fixtures themselves.

    Told by their type, never by asking a fixture what attributes it has: a
    fixture is anything -- on an Appium driver `contexts` is a property that
    asks the device, and this runs in the hook of every failing case (CR38).
    """
    from ipandora.utils.log import logger
    _pages = []

    def _add(page):
        if page not in _pages and not page.is_closed() and not _blank(page):
            _pages.append(page)
    for _name, _value in list((funcargs or {}).items()):
        _kind = _playwright(_value)
        if not _kind:
            continue
        try:
            if _kind == 'Browser':
                for _context in _value.contexts:
                    for _page in _context.pages:
                        _add(_page)
            elif _kind == 'BrowserContext':
                for _page in _value.pages:
                    _add(_page)
            elif _kind == 'Page':
                _add(_value)
        except Exception as exc:  # noqa: BLE001 -- a browser that is gone: the pages found so far are still read
            logger.debug('no pages from the fixture %s: %s', _name, exc)
    return _pages[:SNAPSHOT_PAGES]


def _unquoted(value: str) -> str:
    _value = value.strip()
    if len(_value) >= 2 and _value[0] == _value[-1] and _value[0] in '"\'':
        try:
            return json.loads(_value) if _value[0] == '"' else _value[1:-1]
        except ValueError:
            return _value[1:-1]
    return _value


def _spaced(value: str) -> str:
    """As a snapshot writes a value: trimmed, every run of white space one space."""
    return ' '.join(str(value).split())


def without_secrets(snapshot: str, secrets) -> str:
    """
    `snapshot` with the value of every field replaced whose value is one of
    `secrets`: only there, as a whole. Compared as the snapshot writes
    values -- trimmed, a tab or several spaces as one space: compared as
    typed, a password with a space at its end was not found (CR37).
    """
    from ipandora.core.report.redact import MASK
    _secrets = {_spaced(_s) for _s in secrets or () if _s and _spaced(_s)}
    if not _secrets:
        return snapshot
    _lines = []
    for _line in snapshot.splitlines():
        _m = _FIELD_LINE.match(_line)
        if _m and _spaced(_unquoted(_m.group('value'))) in _secrets:
            _line = _m.group('head') + MASK
        _lines.append(_line)
    return '\n'.join(_lines)


def snapshot(page) -> str:
    """
    The page as an accessibility snapshot (Playwright's `aria_snapshot`),
    under its title and address, with each frame's under its own address.
    Values of fields that are secret by type or by name are replaced
    (PAGE_FACTS).
    """
    _parts = []
    _frames = [page.main_frame] + [_f for _f in page.frames if _f != page.main_frame][:SNAPSHOT_FRAMES]
    for _frame in _frames:
        _title = ''
        try:
            # Only calls that give up at a time limit: with alert() or confirm() left open a page
            # answers nothing, and page.title() -- which has no limit -- waited for ever, in the
            # hook of a failing case, and the run with it (CR37). A locator's does.
            _facts = _frame.locator('html').evaluate(PAGE_FACTS, SENSITIVE_NAMES, timeout=SNAPSHOT_TIMEOUT)
            _title = str(_facts.get('title') or '')
            _text = without_secrets(_frame.locator('body').aria_snapshot(timeout=SNAPSHOT_TIMEOUT),
                                    _facts.get('secrets') or [])
        except Exception as exc:  # noqa: BLE001 -- a frame that went away, or will not answer: said, not hidden
            _why = str(exc).splitlines()[0][:200]
            if 'Timeout' in _why:
                # the commonest reason a page does not answer at all: alert() / confirm() left open
                _why += '。页面在时限内没有应答；常见原因是有 JavaScript 对话框（alert / confirm）还开着'
            _text = '(no snapshot: {})'.format(_why)
        if _frame == page.main_frame:
            _parts.append('# {}\n# {}'.format(_title, page.url) if _title else '# {}'.format(page.url))
        else:
            _parts.append('# frame {}'.format(_frame.url))
        _parts.append(_text)
    return '\n'.join(_parts) + '\n'


def keep_evidence(nodeid: str, funcargs) -> list:
    """
    The accessibility snapshot of each page the failing case has open, as a
    file and -- its beginning -- in the report. Taken when the case fails,
    before its fixtures close the pages. Nothing for a case without a page.
    """
    _pages = pages_of(funcargs)
    if not _pages:
        return []
    import tempfile
    import time
    from ipandora.core.assertion.visual import ARTIFACTS_VAR
    from ipandora.core.report.redact import redact_text
    from ipandora.utils.log import logger
    _dir = os.environ.get(ARTIFACTS_VAR) or os.path.join(tempfile.gettempdir(), 'ipandora-web')
    os.makedirs(_dir, exist_ok=True)
    _base = os.path.join(_dir, '{}-{}'.format(re.sub(r'[^A-Za-z0-9_.-]+', '_', nodeid)[-100:], int(time.time() * 1000)))
    _out = []
    for _n, _page in enumerate(_pages, 1):
        try:
            _text = redact_text(snapshot(_page))
            _address = redact_text(_page.url)
        except Exception as exc:  # noqa: BLE001 -- evidence must never break the run
            logger.debug('no accessibility snapshot of a page of %s: %s', nodeid, exc)
            continue
        _path = '{}-page{}.aria.yaml'.format(_base, _n)
        with open(_path, 'w', encoding='utf-8') as _f:
            _f.write(_text)
        _quoted = _text if len(_text) <= SNAPSHOT_QUOTED else \
            _text[:SNAPSHOT_QUOTED].rsplit('\n', 1)[0] + '\n… (truncated, {} chars in the file)\n'.format(len(_text))
        _out.append({'kind': 'a11y-snapshot', 'path': os.path.abspath(_path), 'group': _address, 'text': _quoted})
    for _entry in _out:
        recorder.add_artifact(_entry)
    return _out


# -- memory across runs -------------------------------------------------------------

def artifacts_dir(run_id: str) -> str:
    from ipandora.core.runner import store
    return os.path.join(os.path.dirname(store.runs_dir()), 'artifacts', run_id)


def memory_path() -> str:
    _path = os.environ.get(MEMORY_VAR)
    if _path:
        return _path
    from ipandora.core.runner import store
    return os.path.join(os.path.dirname(store.runs_dir()), 'locators.json')


def _load() -> dict:
    _path = memory_path()
    if _MEMORY['path'] != _path:
        try:
            with open(_path, encoding='utf-8') as _f:
                _data = json.load(_f)
        except (OSError, ValueError):
            _data = {}
        _MEMORY.update(path=_path, data=_data if isinstance(_data, dict) else {})
    return _MEMORY['data']


def remembered(nodeid: str, selector: str) -> Optional[Dict[str, str]]:
    return (_load().get(nodeid) or {}).get(selector)


def remember(result) -> None:
    """
    Keep what each passing case's locators pointed at, for the next run.

    Main process, after a run -- workers only read. A failing case is not
    remembered: what it touched is exactly what is in question.
    """
    _updates = {_c.nodeid: _c.locators for _c in getattr(result, 'cases', ())
                if _c.outcome == 'passed' and getattr(_c, 'locators', None)}
    if not _updates:
        return
    _path = memory_path()
    os.makedirs(os.path.dirname(_path) or '.', exist_ok=True)
    # Two runs finishing together -- two CI jobs, the MCP server and a
    # terminal -- read, merged and wrote the same file, and shared one '.tmp'
    # name: one run's locators were lost, or a half-written temp file was
    # moved into place. Read-modify-write under a lock, temp file per process.
    from ipandora.core.runner.plugin import ResourceLock
    _lock = ResourceLock(_path + '.lock')
    _locked = _lock.acquire(10.0)
    try:
        try:
            with open(_path, encoding='utf-8') as _f:
                _data = json.load(_f)
        except (OSError, ValueError):
            _data = {}
        if not isinstance(_data, dict):
            _data = {}
        for _nodeid, _locators in _updates.items():
            _data.setdefault(_nodeid, {}).update(_locators)
        _tmp = '{}.{}.tmp'.format(_path, os.getpid())
        with open(_tmp, 'w', encoding='utf-8') as _f:
            json.dump(_data, _f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(_tmp, _path)
    finally:
        if _locked:
            _lock.release()
    _MEMORY.update(path=None, data=None)


@contextmanager
def nested_session():
    """
    Let run() start a pytest session while another one's test is running.

    pytest-playwright wraps every test in Playwright's soft-assertion scope,
    which is one process-wide global that refuses to nest. run() is meant to
    be called anywhere in a process -- including from inside a test, which is
    how this framework tests itself -- and the inner session's first test
    failed with "nested soft assertion scopes are not supported". The outer
    scope is set aside for the inner session and put back after.
    """
    try:
        from playwright._impl import _assertions
    except ImportError:
        yield
        return
    _outer = getattr(_assertions, '_soft_errors', None)
    _assertions._soft_errors = None
    try:
        yield
    finally:
        _assertions._soft_errors = _outer


# -- config: conf/<env>.yaml `web:` onto pytest-playwright -----------------------------

def pytest_args(existing, output_dir: str = '') -> list:
    """
    --screenshot / --tracing on failure, plus web.base_url and web.browser from
    the config, for whatever the caller did not already pass.

    `--output` gets a folder of its own per run: pytest-playwright empties its
    output folder when a session starts, so with the shared default
    (test-results) the next run would delete the screenshot an archived report
    still points to.
    """
    import importlib.util
    if importlib.util.find_spec('pytest_playwright') is None:
        return []
    from ipandora.core.schedule.runtime import Runtime
    _given = ' '.join(existing)
    _args = []
    # values attached (`--output=...`): a separate one is taken by pytest for a
    # possible path when it decides the rootdir (core/runner/api.py BASE_ARGS)
    if '--screenshot' not in _given:
        _args.append('--screenshot=only-on-failure')
    if '--tracing' not in _given:
        _args.append('--tracing={}'.format(Runtime.Web.trace))
    if '--output' not in _given and output_dir:
        _args.append('--output={}'.format(output_dir))
    if '--base-url' not in _given and Runtime.Web.base_url:
        _args.append('--base-url={}'.format(Runtime.Web.base_url))
    if '--browser' not in _given.replace('--browser-channel', '') and Runtime.Web.browser:
        _args.append('--browser={}'.format(Runtime.Web.browser))
    return _args


# -- login state: page_as (docs/design/decisions/17 §2.5) ----------------------------------

def _cookie_domain(cookie_domain: str, host: str) -> str:
    """
    The domain as Playwright wants it. A leading dot is kept: it is what makes
    a cookie set with Domain=shop.example reach www.shop.example, and without
    it Playwright treats the cookie as host-only. http.cookiejar names a
    dotless host such as `localhost` 'localhost.local'; that name is turned
    back into the host's own, never into some other host's.
    """
    _domain = cookie_domain or host
    _bare = _domain.lstrip('.')
    if _bare.endswith('.local') and '.' not in _bare[:-len('.local')]:
        return _bare[:-len('.local')]
    return _domain


def _http_only(cookie) -> bool:
    _rest = getattr(cookie, '_rest', None) or {}
    return any(str(_k).lower() == 'httponly' for _k in _rest)


def browser_cookies(cookies, base_url: str = '') -> list:
    """
    Cookies from an HTTP session, as Playwright's add_cookies() takes them.

    Not via a storage-state file: requests' cookies carry no SameSite. A
    cookie with no domain (from a dict) gets web.base_url's host and path
    '/'; a cookie the server scoped keeps its own domain -- leading dot
    included -- and path. Values are text, which is all Playwright accepts.
    """
    from urllib.parse import urlsplit
    _host = (urlsplit(base_url).hostname or '') if base_url else ''
    _out = []
    if cookies is None:
        return _out
    if isinstance(cookies, dict):
        _items = [(_k, _v, None) for _k, _v in cookies.items()]
    else:
        _items = [(_c.name, _c.value, _c) for _c in cookies]
    for _name, _value, _c in _items:
        _domain = _cookie_domain(getattr(_c, 'domain', '') if _c is not None else '', _host)
        if not _domain:
            raise ValueError('cookie {!r} has no domain: set web.base_url so page_as knows '
                             'which site it belongs to'.format(_name))
        _entry = {'name': str(_name), 'value': '' if _value is None else str(_value),
                  'domain': _domain,
                  'path': (getattr(_c, 'path', '') or '/') if _c is not None else '/'}
        if _c is not None:
            _entry['secure'] = bool(_c.secure)
            _entry['httpOnly'] = _http_only(_c)
            if _c.expires:
                _entry['expires'] = float(_c.expires)
        _out.append(_entry)
    return _out


def credential_from_browser(context, local_storage_key: str = None):
    """
    A Credential from a logged-in browser context: its cookies, and with
    `local_storage_key`, a Bearer token read from localStorage.
    """
    import requests
    from ipandora.core import auth
    _jar = requests.cookies.RequestsCookieJar()
    for _c in context.cookies():
        _jar.set(_c['name'], _c['value'], domain=_c.get('domain', ''), path=_c.get('path', '/'))
    if local_storage_key:
        for _origin in context.storage_state().get('origins', []):
            for _item in _origin.get('localStorage', []):
                if _item.get('name') == local_storage_key:
                    _cred = auth.Bearer(_item.get('value', ''))
                    _cred.cookies = _jar
                    return _cred
        raise LookupError('no {!r} in the browser\'s localStorage'.format(local_storage_key))
    return auth.Cookies(_jar)


def share_with_api(name: str, context_or_page, local_storage_key: str = None):
    """
    The other direction (§2.5): a login only the browser can complete (SSO,
    an OAuth code flow), handed to the same identity's HTTP requests. Call it
    with the context or page of page_as(name) -- typically a provider that
    logs in with web_login -- and API calls as `name` use that login from
    then on. Not from inside Provider.login(): pytest-playwright already
    drives the browser in this thread, and a second Playwright cannot start.
    """
    from ipandora.core import auth
    _context = getattr(context_or_page, 'context', context_or_page)
    _cred = credential_from_browser(_context, local_storage_key)
    auth.store(name, _cred)
    return _cred


def _base_url(request) -> str:
    try:
        return request.getfixturevalue('base_url') or ''
    except Exception:  # noqa: BLE001 -- no base_url fixture: fall back to the config
        from ipandora.core.schedule.runtime import Runtime
        return str(Runtime.Web.base_url or '')


SETTLE_MS = 3000
"""How long page_as lets a page settle before checking it is logged in."""


def _settle(page) -> bool:
    """Wait for the network to go quiet, up to SETTLE_MS. False if it never did."""
    try:
        page.wait_for_load_state('networkidle', timeout=SETTLE_MS)
    except Exception:  # noqa: BLE001 -- a page that never goes idle is checked as it is
        return False
    return True


def open_as(new_context, name: str, url: str = None, base_url: str = '',
            login_context=None, context_args: dict = None):
    """page_as without pytest: a page whose context carries `name`'s login."""
    from ipandora.core import auth
    _provider = auth.provider()
    _checked = _provider is not None and auth.managed(name)
    from ipandora.core import tracing
    for _attempt in (1, 2):
        _context = _context_for(new_context, _provider, name, base_url,
                                login_context or new_context, context_args or {})
        tracing.browser(_context, base_url)
        _page = _context.new_page()
        if not url:
            return _page
        _page.goto(url)
        _ok = _provider.web_logged_in(_page) if _checked else None
        if _ok is True and _provider.login_url:
            # a single-page app checks its session after `load` and sends
            # itself to the login page from script: let it settle first
            _settle(_page)
            _ok = _provider.web_logged_in(_page)
        if _ok is not False:
            return _page
        # sent to the login page: the saved state or cookie is stale. Once more
        # from a fresh login, then it is not the page's problem but the login's
        _landed = _page.url
        _context.close()
        auth.forget(name)
    raise auth.login_failed(name, RuntimeError('{} still lands on the login page ({}) after a '
                                               'fresh login'.format(url, _landed)), 'page')


def _context_for(new_context, provider, name, base_url, login_context, context_args):
    from ipandora.core import auth
    if provider is None or not auth.managed(name):
        if name not in (auth.DEFAULT, auth.ANONYMOUS):
            raise ValueError('page_as({!r}): no login provider manages this identity; register '
                             'one with auth.provider(...) in conftest.py'.format(name))
        return new_context()
    if provider.logs_in_with_page():
        if 'storage_state' in context_args:
            raise ValueError('page_as({!r}) with a page login cannot also take the storage_state '
                             'set in browser_context_args; remove one of the two'.format(name))
        _state = auth.BROWSER_STATES.get(name)
        if _state is None:
            # not traced: the login types a password, and a retained trace
            # of it would end up in a CI artifact
            _login = login_context()
            try:
                with auth.logging_in_as():
                    try:
                        provider.web_login(name, _login.new_page())
                    except Exception as exc:  # noqa: BLE001 -- reported as a login failure
                        raise auth.login_failed(name, exc, 'page login') from exc
                _state = _login.storage_state(indexed_db=bool(provider.web_indexed_db))
            finally:
                _login.close()
            auth.keep_browser_state(name, _state)
        _context = new_context(storage_state=_state)
        provider.web_prepare(name, None, _context)
        return _context
    # the API login: the identity's HTTP session logs in, its cookies go to the browser
    from ipandora.core.schedule.session import SessionManager
    with auth.identity(name):
        _session = SessionManager.getSession()
        _version, _credential = auth.credential(name, session=_session)
        _cookies = _credential.cookies if _credential.cookies is not None else _session.cookies
    _list = browser_cookies(_cookies, base_url)      # before the context: may raise
    _context = new_context()
    try:
        if _list:
            _context.add_cookies(_list)
        _headers = provider.web_headers and _credential.headers
        if _headers:
            # added to what the suite's browser_context_args set, not instead
            _context.set_extra_http_headers(dict(context_args.get('extra_http_headers') or {},
                                                 **_credential.headers))
        _delivered = provider.web_prepare(name, _credential, _context)
        if not _list and not _headers and not _delivered:
            raise ValueError(
                'page_as({!r}): the credential has no cookies for the browser. A token in a header '
                'reaches the browser by setting web_headers = True on the provider, by putting it '
                'into storage in web_prepare() and returning True, or by logging in with the page '
                '(web_login)'.format(name))
    except Exception:
        _context.close()
        raise
    return _context


class ContextDefaults:
    """
    web.viewport onto pytest-playwright's browser_context_args.

    Registered as a plugin only when pytest-playwright is loaded, after it, so
    this definition is the one pytest uses and the one it overrides is handed
    in. What the suite's own conftest sets still wins over both.
    """

    # a class method: pytest 10 refuses a session's fixture bound to an instance, and 9.2 warns of it
    @pytest.fixture(scope='session')
    @classmethod
    def browser_context_args(cls, browser_context_args):
        from ipandora.core.schedule.runtime import Runtime
        _args = dict(browser_context_args)
        _viewport = Runtime.Web.viewport
        if _viewport and 'viewport' not in _args:
            _args['viewport'] = {'width': int(_viewport['width']),
                                 'height': int(_viewport['height'])}
        return _args

    @pytest.fixture
    def context(self, context, request):
        """pytest-playwright's context, its requests to the application traced (core/tracing.py)."""
        from ipandora.core import tracing
        tracing.browser(context, _base_url(request))
        return context

    @pytest.fixture
    def page_as(self, new_context, browser, browser_context_args, request):
        """
        page_as('buyer') -> a new page, in its own browser context, logged in
        as buyer. Each call is a separate context, so one case can hold a
        buyer and a seller side by side. page_as('buyer', '/orders/7') opens
        the page and checks it did not land on the login page (see
        Provider.login_url).

        Built with pytest-playwright's new_context, not by overriding
        browser_context_args per test, which keeps only the first test logged
        in (playwright-python #2151).
        """
        _base = _base_url(request)
        _args = dict(browser_context_args)

        def _login_context():
            return browser.new_context(**_args)

        def _open(name: str, url: str = None):
            return open_as(new_context, name, url, base_url=_base,
                           login_context=_login_context, context_args=_args)
        return _open
