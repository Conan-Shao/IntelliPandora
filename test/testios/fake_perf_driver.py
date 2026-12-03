# -*- coding: utf-8 -*-
"""
A stand-in for the XCUITest driver's performance recording (`mobile:
startPerfRecord` / `stopPerfRecord`, `mobile: deviceInfo`, the Home button)
and samples of what `xctrace export` prints: a table of contents, an
Activity Monitor table and a hitches table, in the form xctrace writes them
(a <schema> of columns, rows of typed cells, a value written once with an
id and referred back to with ref, an empty cell a <sentinel/>).
"""
import base64
import io
import zipfile

from test.testios.fake_driver import BUNDLE, FakeDriver

TOC = '''<?xml version="1.0"?>
<trace-toc>
  <run number="1">
    <info><target><device platform="iOS Simulator" name="iPhone 16" os-version="18.2"/></target></info>
    <data>
      <table schema="{schema}" target-pid="4242"/>
      <table schema="activity-monitor-system"/>
    </data>
  </run>
</trace-toc>
'''

ACTIVITY = '''<?xml version="1.0"?>
<trace-query-result>
<node xpath='//trace-toc[1]/run[1]/data[1]/table[1]'><schema name="{schema}">
<col><mnemonic>start</mnemonic><name>Sample Time</name><engineering-type>start-time</engineering-type></col>
<col><mnemonic>process</mnemonic><name>Process</name><engineering-type>process</engineering-type></col>
<col><mnemonic>cpu-percent</mnemonic><name>% CPU</name><engineering-type>system-cpu-percent</engineering-type></col>
<col><mnemonic>memory-physical-footprint</mnemonic><name>Memory</name><engineering-type>size-in-bytes</engineering-type></col>
</schema>
<row><start-time id="1" fmt="00:00.500.000">500000000</start-time><process id="2" fmt="Shop (4242)"><pid id="3" fmt="4242">4242</pid></process><system-cpu-percent id="4" fmt="10.0%">10.0</system-cpu-percent><size-in-bytes id="5" fmt="50.00 MiB">52428800</size-in-bytes></row>
<row><start-time id="6" fmt="00:01.000.000">1000000000</start-time><process ref="2"/><system-cpu-percent id="7" fmt="30.0%">30.0</system-cpu-percent><size-in-bytes id="8" fmt="60.00 MiB">62914560</size-in-bytes></row>
<row><start-time id="9" fmt="00:01.000.000">1000000000</start-time><process id="10" fmt="SpringBoard (99)"><pid id="11" fmt="99">99</pid></process><system-cpu-percent id="12" fmt="90.0%">90.0</system-cpu-percent><size-in-bytes id="13" fmt="300.00 MiB">314572800</size-in-bytes></row>
<row><start-time id="14" fmt="00:01.500.000">1500000000</start-time><process ref="2"/><system-cpu-percent ref="4"/><sentinel/></row>
</node>
</trace-query-result>
'''

HITCHES = '''<?xml version="1.0"?>
<trace-query-result>
<node xpath='//trace-toc[1]/run[1]/data[1]/table[2]'><schema name="hitches">
<col><mnemonic>start</mnemonic><name>Start</name><engineering-type>start-time</engineering-type></col>
<col><mnemonic>duration</mnemonic><name>Duration</name><engineering-type>duration</engineering-type></col>
<col><mnemonic>process</mnemonic><name>Process</name><engineering-type>process</engineering-type></col>
</schema>
<row><start-time id="1" fmt="00:01.000">1000000000</start-time><duration id="2" fmt="25.00 ms">25000000</duration><process id="3" fmt="Shop (4242)"><pid id="4" fmt="4242">4242</pid></process></row>
<row><start-time id="5" fmt="00:02.000">2000000000</start-time><duration id="6" fmt="15.00 ms">15000000</duration><process ref="3"/></row>
<row><start-time id="7" fmt="00:02.500">2500000000</start-time><duration ref="6"/><process id="8" fmt="SpringBoard (99)"><pid id="9" fmt="99">99</pid></process></row>
</node>
</trace-query-result>
'''


def zipped_trace(name='appium_perf__Activity_Monitor__1.trace') -> str:
    """What stopPerfRecord returns: the .trace bundle (a directory), zipped, in base64."""
    _buffer = io.BytesIO()
    with zipfile.ZipFile(_buffer, 'w') as _z:
        _z.writestr(name + '/form.template', b'template')
        _z.writestr(name + '/Trace1.run/data', b'data')
    return base64.b64encode(_buffer.getvalue()).decode('ascii')


class PerfDriver(FakeDriver):
    """FakeDriver that also records with Instruments' templates."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.caps.update({'platformVersion': '18.2', 'deviceName': 'iPhone 16'})
        self.device = {'name': 'iPhone 16', 'model': 'iPhone', 'isSimulator': True}
        self.unsupported = set()
        """Templates whose recording fails to start, as one this device cannot record would."""
        self.recording = {}
        self.front = BUNDLE

    def execute(self, driver_command, params=None):
        from selenium.webdriver.remote.command import Command
        params = params or {}
        if driver_command == Command.W3C_EXECUTE_SCRIPT:
            _script, _args = params.get('script'), (params.get('args') or [{}])
            _arg = _args[0] if _args else {}
            if _script == 'mobile: deviceInfo':
                return {'value': dict(self.device)}
            if _script == 'mobile: activeAppInfo':
                return {'value': {'name': 'Shop', 'pid': 4242, 'bundleId': self.front}}
            if _script == 'mobile: startPerfRecord':
                self.calls.append(('startPerfRecord', _arg.get('profileName'), _arg.get('pid')))
                if _arg.get('profileName') in self.unsupported:
                    raise RuntimeError("There is no .trace file found for performance profile '{}'. Make sure "
                                       "the profile is supported on this device.".format(_arg.get('profileName')))
                self.recording[_arg.get('profileName')] = True
                return {'value': None}
            if _script == 'mobile: stopPerfRecord':
                self.calls.append(('stopPerfRecord', _arg.get('profileName')))
                self.recording.pop(_arg.get('profileName'), None)
                return {'value': zipped_trace()}
            if _script == 'mobile: pressButton':
                self.calls.append(('pressButton', _arg.get('name')))
                return {'value': None}
        return super().execute(driver_command, params)
