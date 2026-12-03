# -*- coding: utf-8 -*-
"""
A device that answers the shell commands core/perf.py sends, with output in
the form real devices print it (Android 13 / 14, captured from an emulator
and trimmed). What a test changes is the numbers in it: the launch times,
the frames, the CPU ticks.
"""
from types import SimpleNamespace

from test.testandroid.fake_device import PACKAGE, FakeDevice

ACTIVITY = PACKAGE + '/.MainActivity'

START = '''Starting: Intent {{ act=android.intent.action.MAIN cat=[android.intent.category.LAUNCHER] cmp={comp} }}
Status: ok
LaunchState: {state}
Activity: {comp}
TotalTime: {ms}
WaitTime: {wait}
Complete
'''

NOT_STARTED = '''Starting: Intent { cmp=com.example.shop/.Nope }
Error type 3
Error: Activity class {com.example.shop/com.example.shop.Nope} does not exist.
'''

RESOLVED = '''priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=false
{}
'''.format(ACTIVITY)

FRAMES = '''Applications Graphics Acceleration Info:
Uptime: 1067468 Realtime: 1067468

** Graphics info for pid 4242 [com.example.shop] **

Stats since: 1047061458823ns
Total frames rendered: {total}
Janky frames: {janky} (8.33%)
Janky frames (legacy): 99 (82.50%)
50th percentile: {p50}ms
90th percentile: {p90}ms
95th percentile: 20ms
99th percentile: {p99}ms
Number Missed Vsync: 2
Number High input latency: 0
Number Slow UI thread: 5
'''

MEMINFO = '''Applications Memory Usage (in Kilobytes):
Uptime: 1067879 Realtime: 1067879

** MEMINFO in pid 4242 [com.example.shop] **
                   Pss  Private  Private  SwapPss      Rss     Heap     Heap     Heap
                 Total    Dirty    Clean    Dirty    Total     Size    Alloc     Free
                ------   ------   ------   ------   ------   ------   ------   ------
  Native Heap     8120     8076        0        0     9512    12288    10442     1845
  Dalvik Heap     4210     4140        0        0    10840     6182     3091     3091
        TOTAL    {pss}    40160     3012        0    90112    18470    13533     4936

 App Summary
                       Pss(KB)                        Rss(KB)
                        ------                         ------
           Java Heap:     6012                          15688
         Native Heap:     8076                           9512
               TOTAL:    {pss}       TOTAL RSS:    90112       TOTAL SWAP PSS:        0
'''

PACKAGE_INFO = '''Packages:
  Package [com.example.shop] (5a3c2e1):
    versionCode=42 minSdk=24 targetSdk=34
    versionName=3.2.1
'''

STAT = '4242 (com.example.shop) S 300 300 0 0 -1 1077952832 12345 0 0 0 {utime} {stime} 0 0 20 0 30 0 5000 0 0'


class PerfDevice(FakeDevice):
    """FakeDevice that also answers am / dumpsys / getprop / /proc the way a device does."""

    starts = [612, 640, 598, 605, 630, 615, 620]
    """Launch times answered in turn (cycling): the first is the warm-up."""
    frames = {'total': 120, 'janky': 10, 'p50': 8, 'p90': 14, 'p99': 32}
    pss = 51200
    tick = 25
    """CPU ticks the app spends between two reads of its /proc/<pid>/stat."""
    emulator = False
    fail_start = False

    def __init__(self, serial='emulator-5554'):
        super().__init__(serial)
        self.launch = 0
        self.ticks = 1000
        self.hz = '100\n'
        self.frame_step = 0
        """Added to the 90th percentile at each read of the frames: tells the runs apart."""
        self.frame_reads = 0
        self.restarting = False
        """Each pidof answers another process: the app restarted during every run."""
        self.pidofs = 0
        self.stat_readable = True
        self.qemu_prop = 'ro.kernel.qemu'
        self.running = True
        self.model = 'Pixel 7'

    def answer(self, args):
        _cmd = list(args)
        if _cmd[:1] == ['pidof'] and not self.running:
            return ''
        if _cmd[:2] == ['dumpsys', 'gfxinfo'] and not self.running:
            return 'No process found for: {}\n'.format(_cmd[2])
        if _cmd[:2] == ['dumpsys', 'meminfo'] and not self.running:
            return 'No process found for: {}\n'.format(_cmd[2])
        if _cmd[:1] == ['getprop']:
            return {'ro.product.manufacturer': 'Google', 'ro.product.model': self.model,
                    'ro.build.version.release': '14',
                    'ro.kernel.qemu': '', 'ro.boot.qemu': '',
                    **({self.qemu_prop: '1'} if self.emulator else {})}.get(_cmd[1], '') + '\n'
        if _cmd[:3] == ['cmd', 'package', 'resolve-activity']:
            return RESOLVED
        if _cmd[:2] == ['am', 'start']:
            if self.fail_start:
                return NOT_STARTED
            _ms = type(self).starts[self.launch % len(type(self).starts)]
            self.launch += 1
            return START.format(comp=_cmd[-1], state='COLD' if '-S' in _cmd else 'HOT', ms=_ms, wait=_ms + 8)
        if _cmd[:2] == ['dumpsys', 'gfxinfo']:
            if _cmd[-1] == 'reset':
                return ''
            _frames = dict(type(self).frames)
            _frames['p90'] += self.frame_step * self.frame_reads
            self.frame_reads += 1
            return FRAMES.format(**_frames)
        if _cmd[:2] == ['dumpsys', 'meminfo']:
            return MEMINFO.format(pss=type(self).pss)
        if _cmd[:2] == ['dumpsys', 'package']:
            return PACKAGE_INFO
        if _cmd[:1] == ['pidof'] and self.restarting:
            self.pidofs += 1
            return '{}\n'.format(4242 + self.pidofs)
        if _cmd[:1] == ['cat'] and _cmd[1].endswith('/stat'):
            if not self.stat_readable:
                return 'cat: /proc/4242/stat: No such file or directory\n'
            self.ticks += type(self).tick
            return STAT.format(utime=self.ticks - 200, stime=200)
        if _cmd[:2] == ['getconf', 'CLK_TCK']:
            return self.hz
        if _cmd[:1] == ['input']:
            return ''
        return None

    def shell(self, args, timeout=60):
        _out = self.answer(args)
        if _out is None:
            return super().shell(args, timeout)
        self.calls.append(('shell', tuple(args)))
        self.timeouts.append(timeout)
        return SimpleNamespace(output=_out, exit_code=0)
