# -*- coding: utf-8 -*-
"""
A stand-in for an Appium session: the Appium client's own WebDriver, with
only `execute` -- what goes to the server -- answered here. find_element,
find_elements, page_source, get_screenshot_as_file, get_log, execute_script,
activate_app and terminate_app are the client's real code, so what
core/ios.py patches is the real code too.
"""
import base64
import json

from appium.webdriver.locator_converter import AppiumLocatorConverter
from appium.webdriver.mobilecommand import MobileCommand
from appium.webdriver.switch_to import MobileSwitchTo
from appium.webdriver.webdriver import WebDriver
from appium.webdriver.webelement import WebElement
from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.remote.command import Command

BUNDLE = 'com.example.shop'
UDID = 'SIM-0001'

PAGE_SOURCE = '''<?xml version="1.0" encoding="UTF-8"?>
<AppiumAUT>
  <XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Shop" label="Shop">
    <XCUIElementTypeWindow type="XCUIElementTypeWindow">
      <XCUIElementTypeStaticText type="XCUIElementTypeStaticText" name="title" label="Welcome" value="Welcome"/>
      <XCUIElementTypeButton type="XCUIElementTypeButton" name="sign_in" label="Login"/>
    </XCUIElementTypeWindow>
  </XCUIElementTypeApplication>
</AppiumAUT>'''

WEBVIEW = 'WEBVIEW_4242.1'

PAGE_HTML = '''<!doctype html>
<html><head><title>Cart</title><script>var Login = 1;</script></head>
<body>
  <h1 id="cart-title">Your cart</h1>
  <button id="pay-now" data-testid="pay" aria-label="Pay">Pay now</button>
  <a href="/checkout">Checkout</a>
  <input name="coupon" placeholder="Coupon code">
</body></html>'''

CONSOLE = [
    '{"source": "javascript", "level": "log", "text": "cart loaded", "type": "log"}',
    '{"source": "javascript", "level": "error", "text": "Uncaught TypeError: price is undefined", '
    '"url": "https://shop.example/app.js", "line": 42}',
    '{"source": "network", "level": "warning", "text": "Failed to load resource: 404", "url": "https://shop.example/x.png"}',
]

SYSLOG = [
    'Nov 24 12:00:01 sim Shop[4242] <Notice>: viewDidLoad token=abc',
    'Nov 24 12:00:01 sim OtherApp[1111] <Notice>: not ours',
    'Nov 24 12:00:02 sim Shop[4242] <Error>: GET /cart Authorization: Bearer sk-live-should-not-leak',
]

CRASH_IPS = json.dumps({'app_name': 'Shop', 'bundleID': BUNDLE, 'bug_type': '309'}) + '\n' + json.dumps({
    'procName': 'Shop', 'pid': 4242,
    'exception': {'type': 'EXC_CRASH', 'signal': 'SIGABRT'},
    'termination': {'namespace': 'SIGNAL', 'code': 6},
    'asi': {'CoreFoundation': ["*** Terminating app due to uncaught exception 'NSInvalidArgumentException', "
                               "reason: '-[Cart total]: unrecognized selector sent to instance 0x6000'"]},
})

HANG_IPS = json.dumps({'app_name': 'Shop', 'bundleID': BUNDLE, 'bug_type': '309'}) + '\n' + json.dumps({
    'exception': {'type': 'EXC_CRASH', 'signal': 'SIGKILL'},
    'termination': {'namespace': 'FRONTBOARD', 'code': 0x8BADF00D,
                    'indicator': 'scene-update watchdog transgression'},
})

GUARD_IPS = json.dumps({'app_name': 'Shop', 'bundleID': BUNDLE, 'bug_type': '309'}) + '\n' + json.dumps({
    'procName': 'Shop', 'pid': 0,
    'exception': {'type': 'EXC_GUARD', 'subtype': 'GUARD_TYPE_MACH_PORT'},
    'termination': {'namespace': 'GUARD', 'code': 2305843035917058050},
})
"""What Safari left on the simulator when it was ended between cases (first CI run, M6d); pid set per report."""

CRASH_TEXT = '''Incident Identifier: 0D3B
Process:             Shop [4242]
Identifier:          com.example.shop
Exception Type:  EXC_BAD_ACCESS (SIGSEGV)
Termination Reason: SIGNAL 11 Segmentation fault: 11
'''

class _Executor:
    """The connection selenium's quit() closes."""

    def __init__(self, calls):
        self.calls = calls

    def close(self):
        self.calls.append(('closed',))


DRIVERS = []
"""Every stand-in made, in order: what a run test looks at afterwards."""


class FakeDriver(WebDriver):
    """
    Elements named in `present` (by their locator value) are found; nothing
    else is. In the web view (`WEBVIEW`), `present_web` and the page's HTML
    take their place, as a real web context's page_source is its HTML. A
    session started with `browserName: Safari` starts in the web view.
    """

    def __init__(self, server='http://127.0.0.1:4723', options=None, present=('title', 'sign_in'),
                 present_web=('#cart-title',)):
        _caps = options.to_capabilities() if options is not None else {}
        # no super().__init__(): it would connect to a server
        self.locator_converter = AppiumLocatorConverter()
        self._web_element_cls = WebElement
        self.session_id = 'fake-session'
        # what selenium's quit() reaches before and after sending QUIT
        self._websocket_connection = None
        self._request = None
        self.calls = []
        self.command_executor = _Executor(self.calls)
        self.server, self.options = server, options
        self.present = set(present)
        self.present_web = set(present_web)
        self.source = PAGE_SOURCE
        self.html = PAGE_HTML
        # a Safari session (`browserName`) is in the page from the start
        self.in_context = WEBVIEW if _caps.get('browserName') == 'Safari' else 'NATIVE_APP'
        self._switch_to = MobileSwitchTo(self)
        self.logs = {'syslog': [], 'crashlog': [], 'safariConsole': []}
        self.caps = {'platformName': 'iOS', 'udid': UDID}
        self.broken = set()
        """Commands that fail, to check each piece of evidence is taken on its own."""
        self.app_pid = 4242
        """The app's process: in front from the start; 0 once terminated; a new pid at each launch."""
        self.launches = 0
        self.guard_on_terminate = False
        """Ending the app leaves a crash report -- written late, after the next case's logs were emptied."""
        self._late = []
        DRIVERS.append(self)

    @property
    def capabilities(self):
        return self.caps

    def stop_client(self):
        self.calls.append(('stopped',))

    def execute(self, driver_command, params=None):
        params = params or {}
        if driver_command in self.broken:
            raise RuntimeError('{} failed on the stand-in'.format(driver_command))
        _present = self.present if self.in_context == 'NATIVE_APP' else self.present_web
        if driver_command == MobileCommand.GET_CURRENT_CONTEXT:
            return {'value': self.in_context}
        if driver_command == MobileCommand.CONTEXTS:
            return {'value': ['NATIVE_APP', WEBVIEW]}
        if driver_command == MobileCommand.SWITCH_TO_CONTEXT:
            self.calls.append(('context', params.get('name')))
            self.in_context = params.get('name') or 'NATIVE_APP'
            return {'value': None}
        if driver_command in (Command.FIND_ELEMENT, Command.FIND_CHILD_ELEMENT):
            self.calls.append(('find', params.get('using'), params.get('value')))
            if params.get('value') in _present:
                return {'value': WebElement(self, 'el-{}'.format(params['value']))}
            raise NoSuchElementException('An element could not be located on the page using the given '
                                         'search parameters.')
        if driver_command in (Command.FIND_ELEMENTS, Command.FIND_CHILD_ELEMENTS):
            self.calls.append(('finds', params.get('using'), params.get('value')))
            return {'value': [WebElement(self, 'el-x')] if params.get('value') in _present else []}
        if driver_command == Command.GET_PAGE_SOURCE:
            return {'value': self.source if self.in_context == 'NATIVE_APP' else self.html}
        if driver_command == Command.SCREENSHOT:
            return {'value': base64.b64encode(b'\x89PNG fake').decode('ascii')}
        if driver_command == Command.GET_LOG:
            # Appium hands each entry out once
            _entries, self.logs[params['type']] = self.logs.get(params['type'], []), []
            return {'value': [{'timestamp': 0, 'level': 'ALL', 'message': _m} for _m in _entries]}
        if driver_command == Command.W3C_EXECUTE_SCRIPT:
            _script, _args = params.get('script'), (params.get('args') or [{}])
            if _script == 'mobile: activeAppInfo':
                if not self.app_pid:
                    return {'value': {'name': 'SpringBoard', 'pid': 60, 'bundleId': 'com.apple.springboard'}}
                return {'value': {'name': 'Shop', 'pid': self.app_pid, 'bundleId': BUNDLE}}
            _app = (_args[0] or {}).get('bundleId') or (_args[0] or {}).get('appId')
            _verb = _script.split(': ', 1)[-1]
            self.calls.append((_verb, _app))
            if _verb == 'terminateApp' and self.app_pid and _app == BUNDLE:
                if self.guard_on_terminate:
                    self._late.append(GUARD_IPS.replace('"pid": 0', '"pid": {}'.format(self.app_pid)))
                self.app_pid = 0
            elif _verb in ('activateApp', 'launchApp') and not self.app_pid and _app == BUNDLE:
                self.launches += 1
                self.app_pid = 4242 + self.launches
                # the report of the process ended before arrives now: after the case's logs were emptied
                self.logs['crashlog'].extend(self._late)
                self._late = []
            return {'value': True}
        if driver_command == Command.QUIT:
            self.calls.append(('quit',))
            return {'value': None}
        self.calls.append((driver_command, params))
        return {'value': None}
