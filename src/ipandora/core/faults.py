# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : faults.py
@Time  : 2026-11-06

Fault injection through Toxiproxy (docs/design/decisions/18, D4a): make a
downstream slow, cut it, reset its connections -- inside one case, undone
afterwards whatever happens, and written into the evidence.

    from ipandora.core import faults

    with faults.injected(faults.reset_peer('orders-db')):
        resp = OrderApi().pay(order_id)
    assert_all(status_is(resp, 503), ...)        # degraded cleanly, did not charge twice

The service under test reaches the dependency through a Toxiproxy proxy (its
config points at the proxy's port); faults are toxics on that proxy. This
module talks to Toxiproxy's HTTP API with requests -- nothing to install in
Python; Toxiproxy itself is a separate server the environment runs.

Safety:

- **off unless allowed**: `faults.allowed: true` in the environment's config,
  never in an environment named prod or production. Decision 18: local and CI
  only.
- **always undone**: a context manager; the toxics it added are removed on the
  way out, even when the case fails or raises. What a killed process left
  behind is removed when the next run starts (everything named `ipandora-`),
  and again when a run ends.
- **one injector at a time per proxy**: injecting holds the resource lock
  `fault:<proxy>`, across the workers of a parallel run. Cases that only *use*
  the dependency and must not see the fault declare the same resource:
  `@pytest.mark.resource('fault:orders-db')`.

Triage tells the two apart by the moment: a transport error raised while a
fault is in effect says so in its message, and is "an injected fault the
system did not withstand", not "the environment is down". A real outage
after the block is still the environment.

**A fault has to be hit to count** (decision 36 §A4). A service that does not go
through the proxy withstands anything put on it, and the case read as a pass. So
the backend is asked, as the fault is undone, whether anything met it: the
answer is in the evidence, and a case whose fault nothing met is not a pass
("未覆盖"). A backend that cannot tell says so. A fault that may well not be met
-- "the page does not need the recommendations" -- is injected with
`allow_miss=True`.

Backends (decision 18 addendum, D4b): what injects a fault is a `Backend` --
apply, undo, clean up after a killed run, say where it acts. Toxiproxy is the
built-in one. The rest stays here, whatever the backend: the safety switch,
the lock per target, the evidence, the marker triage reads, undoing on the
way out. A company's or a cloud's fault platform is one more `Backend`,
registered with `faults.register()`; a fault names its backend.
"""
import contextlib
import itertools
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

PREFIX = 'ipandora-'
"""Every toxic this module creates is named with it; cleanup removes only those."""

DEFAULT_URL = 'http://127.0.0.1:8474'
FORBIDDEN_ENVS = ('prod', 'production')

_COUNTER = itertools.count(1)
_TOKEN = '{}{}'.format(PREFIX, os.getpid())


class FaultsNotAllowed(RuntimeError):
    """This environment does not allow fault injection."""


class BackendError(RuntimeError):
    """A fault backend refused a request, or could not be reached."""


class ToxiproxyError(BackendError):
    """Toxiproxy refused a request, or could not be reached."""


@dataclass
class Fault:
    """
    One fault on one target. For Toxiproxy, the target is a proxy and the
    fault a toxic, or the whole proxy disabled (`down`). Another backend reads
    `proxy` as its own target (a service, a set of pods) and `kind` /
    `attributes` as its own vocabulary.
    """
    proxy: str
    kind: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    stream: str = 'downstream'
    toxicity: float = 1.0
    name: str = ''
    backend: str = 'toxiproxy'

    @property
    def target(self) -> str:
        return self.proxy

    def describe(self) -> str:
        # a nested target (Chaos Mesh's pods) by its name: the target itself is already the first argument
        _attrs = ', '.join('{}={}'.format(_k, _v['name'] if isinstance(_v, dict) and 'name' in _v else _v)
                           for _k, _v in sorted(self.attributes.items()) if _k != 'pods')
        return '{}({}{}{}{})'.format(self.kind, self.proxy, ', ' + _attrs if _attrs else '',
                                     '' if self.stream == 'downstream' else ', ' + self.stream,
                                     '' if self.toxicity >= 1 else ', toxicity={:g}'.format(self.toxicity))


STREAMS = ('downstream', 'upstream')


def _acts(fault: Fault) -> Fault:
    """
    The same fault, unless it would do nothing: Toxiproxy takes a latency of 0, and a case that
    injected it "withstood the fault".
    """
    _a, _no = fault.attributes, ''
    if fault.stream not in STREAMS:
        _no = 'stream= is one of {}, not {!r}'.format(', '.join(STREAMS), fault.stream)
    elif not 0 < fault.toxicity <= 1:
        _no = 'toxicity= is the share of connections it acts on, above 0 and at most 1 (0.05 is 5%), not {:g}'.format(
            fault.toxicity)
    elif any(isinstance(_v, (int, float)) and _v < 0 for _v in _a.values()):
        _no = 'less than 0'
    elif fault.kind == 'latency' and not (_a.get('latency') or _a.get('jitter')):
        _no = 'ms= is 0 and there is no jitter: nothing would be slower'
    elif fault.kind == 'bandwidth' and not _a.get('rate'):
        _no = 'kbps= is 0, which Toxiproxy takes for no limit; timeout() lets nothing through'
    elif fault.kind == 'slow_close' and not _a.get('delay'):
        _no = 'ms= is 0: nothing would be slower'
    if _no:
        raise ValueError('faults.{}({!r}): {}'.format(fault.kind, fault.proxy, _no))
    return fault


def latency(proxy: str, ms: int, jitter: int = 0, stream: str = 'downstream', toxicity: float = 1.0) -> Fault:
    """Every chunk of data is held `ms` (± `jitter`) milliseconds."""
    return _acts(Fault(proxy, 'latency', {'latency': int(ms), 'jitter': int(jitter)}, stream, toxicity))


def bandwidth(proxy: str, kbps: int, stream: str = 'downstream') -> Fault:
    """At most `kbps` KB/s gets through."""
    return _acts(Fault(proxy, 'bandwidth', {'rate': int(kbps)}, stream))


def timeout(proxy: str, ms: int = 0, stream: str = 'downstream') -> Fault:
    """Nothing gets through; after `ms` the connection is closed (0: held open, silent, until undone)."""
    return _acts(Fault(proxy, 'timeout', {'timeout': int(ms)}, stream))


def reset_peer(proxy: str, after_ms: int = 0, stream: str = 'downstream', toxicity: float = 1.0) -> Fault:
    """Connections are reset (TCP RST) after `after_ms`: an abrupt failure, not a clean close."""
    return _acts(Fault(proxy, 'reset_peer', {'timeout': int(after_ms)}, stream, toxicity))


def slow_close(proxy: str, ms: int, stream: str = 'downstream') -> Fault:
    """Closing the connection is delayed by `ms`."""
    return _acts(Fault(proxy, 'slow_close', {'delay': int(ms)}, stream))


def down(proxy: str) -> Fault:
    """The proxy is disabled: new connections are refused, open ones dropped."""
    return Fault(proxy, 'down')


# -- configuration ---------------------------------------------------------------------------

def _settings() -> Dict[str, Any]:
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.common.dictutils import DictUtils
    return DictUtils.safe_get(Runtime.settings, 'faults') or {}


def _env_name() -> str:
    from ipandora.core.schedule.runtime import Runtime
    return str(getattr(Runtime.Option, 'env', '') or os.environ.get('IPANDORA_ENV', '') or '')


def allowed() -> bool:
    """Whether this environment allows injection: `faults.allowed: true`, and not production."""
    if _env_name().lower() in FORBIDDEN_ENVS:
        return False
    return _settings().get('allowed') is True


def _require_allowed() -> None:
    _env = _env_name()
    if _env.lower() in FORBIDDEN_ENVS:
        raise FaultsNotAllowed('fault injection is never allowed in the {!r} environment'.format(_env))
    if _settings().get('allowed') is not True:
        raise FaultsNotAllowed('fault injection is off in this environment ({}): set `faults: {{allowed: true}}` '
                               'in its conf/<env>.yaml -- local and CI environments only'.format(_env or 'default'))


# -- backends --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Hit:
    """
    Whether anything met a fault while it was in effect: True, False, or None when the backend cannot
    tell -- and why, for the report. "Cannot tell" is never True.
    """
    hit: Optional[bool]
    why: str


class Backend:
    """
    What injects faults. Subclass it to reach another fault platform, and
    register it (register()); a Fault names it in `backend`.

    A backend only applies and undoes. The framework keeps the rest, the same
    for every backend: injection is off unless the environment allows it; one
    injector at a time per target (resource lock `fault:<target>`); every
    fault is written into the case's evidence with its start and end; a
    transport error raised while it is in effect is marked, so triage says
    "injected", not "environment"; and it is undone on the way out, also when
    the case fails. What a backend must guarantee:

    - `apply(fault)` returns once the fault is in effect, or raises
      BackendError (nothing applied);
    - `undo(fault)` removes exactly that fault -- it may be called for a fault
      already gone, and must not fail then;
    - everything it creates is named with `fault.name`, which starts with
      PREFIX, so `clean()` can find what a killed run left behind and remove
      only that.

    What it may answer besides: whether the fault was hit. `watch(fault)` is
    called just before it is applied, and `hit(fault, mark)` just before it is
    undone, with what watch() returned -- a counter's value, say. When that
    cannot tell, `hit_after(fault, mark)` is asked once it is undone. Without
    them the report says that nobody can tell. A fault that a shared fixture
    keeps in effect is asked about case by case: watch() as one begins, hit()
    as it ends.
    """

    name = ''

    def where(self) -> str:
        """Where it acts, for the evidence (an API's address, a cluster's context)."""
        return self.name

    def apply(self, fault: Fault) -> None:
        raise NotImplementedError

    def undo(self, fault: Fault) -> None:
        raise NotImplementedError

    def clean(self) -> List[str]:
        """Remove every fault named PREFIX...; return what was removed."""
        return []

    def watch(self, fault: Fault) -> Any:
        """What hit() needs to tell what came after now."""
        return None

    def hit(self, fault: Fault, mark: Any) -> Hit:
        """Whether anything met `fault` since watch()."""
        return Hit(None, '这个后端不报告有没有流量经过')

    def hit_after(self, fault: Fault, mark: Any) -> Optional[Hit]:
        """The same, once `fault` is undone and hit() could not tell. None: nor can this."""
        return None


_BACKENDS: Dict[str, Any] = {}


def register(name: str, factory) -> None:
    """
    Make `factory()` the backend of faults whose `backend` is `name`. A
    factory, not an instance: it is created when a case injects, so it can
    read the environment's config then.
    """
    if not name or not callable(factory):
        raise ValueError('register(name, factory): a name and a callable that returns a Backend')
    _BACKENDS[name] = factory


def backend(name: str) -> Backend:
    """The backend registered as `name`."""
    if name not in _BACKENDS:
        raise ValueError('no fault backend named {!r}: registered are {}'.format(name, ', '.join(sorted(_BACKENDS))))
    return _BACKENDS[name]()


def configured() -> List[str]:
    """
    The backends this environment uses -- `faults.backends` in its config,
    default toxiproxy -- the ones cleaned up when a run starts and ends.
    """
    _names = _settings().get('backends') or ['toxiproxy']
    if isinstance(_names, str):
        _names = [_names]
    return [str(_n) for _n in _names]


# -- Toxiproxy -------------------------------------------------------------------------------

DIRECT = {'http': None, 'https': None, 'all': None}
"""No HTTP proxy of the environment's between us and Toxiproxy. `all` too: with ALL_PROXY set and no
NO_PROXY, a local Toxiproxy was asked for through the proxy, and was "not reachable"."""

_SERIES = re.compile(r'^toxiproxy_proxy_received_bytes_total\{(?P<labels>.*)\}\s+(?P<value>\S+)', re.MULTILINE)
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
NO_METRICS = 'Toxiproxy 没有带 -proxy-metrics 启动，不记录有没有流量经过'


class Toxiproxy(Backend):
    """A small client for Toxiproxy's HTTP API (v2), and the built-in backend."""

    name = 'toxiproxy'

    def __init__(self, url: Optional[str] = None, timeout: float = 5.0):
        self.url = (url or _settings().get('toxiproxy') or os.environ.get('TOXIPROXY_URL') or DEFAULT_URL).rstrip('/')
        self.timeout = timeout

    def _call(self, method: str, path: str, body=None, ok=(200, 201, 204)):
        import requests
        try:
            _r = requests.request(method, self.url + path, json=body, timeout=self.timeout,
                                  proxies=DIRECT)
        except requests.RequestException as exc:
            raise ToxiproxyError('Toxiproxy at {} is not reachable: {}'.format(self.url, exc)) from None
        if _r.status_code not in ok:
            raise ToxiproxyError('Toxiproxy {} {} answered {}: {}'.format(method, path, _r.status_code,
                                                                       _r.text.strip()[:300]))
        try:
            return _r.json() if _r.content else None
        except ValueError:
            return None

    def version(self) -> str:
        import requests
        try:
            return requests.get(self.url + '/version', timeout=self.timeout,
                                proxies=DIRECT).text.strip()
        except requests.RequestException as exc:
            raise ToxiproxyError('Toxiproxy at {} is not reachable: {}'.format(self.url, exc)) from None

    def proxies(self) -> Dict[str, Dict[str, Any]]:
        return self._call('GET', '/proxies') or {}

    def proxy(self, name: str, listen: str, upstream: str) -> Dict[str, Any]:
        """The proxy `name`, created if missing, updated if it points elsewhere."""
        _existing = self.proxies().get(name)
        if _existing is None:
            return self._call('POST', '/proxies', {'name': name, 'listen': listen, 'upstream': upstream,
                                                   'enabled': True})
        if _existing.get('upstream') != upstream or _existing.get('listen') != listen:
            return self._call('POST', '/proxies/{}'.format(name), {'listen': listen, 'upstream': upstream})
        return _existing

    def delete_proxy(self, name: str) -> None:
        self._call('DELETE', '/proxies/{}'.format(name), ok=(200, 204, 404))

    def enable(self, name: str, enabled: bool) -> None:
        self._call('POST', '/proxies/{}'.format(name), {'enabled': enabled})

    def add_toxic(self, fault: Fault) -> None:
        self._call('POST', '/proxies/{}/toxics'.format(fault.proxy),
                   {'name': fault.name, 'type': fault.kind, 'stream': fault.stream,
                    'toxicity': fault.toxicity, 'attributes': fault.attributes})

    def remove_toxic(self, proxy: str, name: str) -> None:
        self._call('DELETE', '/proxies/{}/toxics/{}'.format(proxy, name), ok=(200, 204, 404))

    def received(self, proxy: str) -> Optional[Dict[str, float]]:
        """
        The bytes `proxy` has read since Toxiproxy started, by stream: what the client sent (upstream)
        and what the dependency answered (downstream). None when it does not count them: it does when
        started with -proxy-metrics.
        """
        import requests
        try:
            _r = requests.get(self.url + '/metrics', timeout=self.timeout, proxies=DIRECT)
        except requests.RequestException as exc:
            raise ToxiproxyError('Toxiproxy at {} is not reachable: {}'.format(self.url, exc)) from None
        if _r.status_code != 200:
            return None
        _all = [(dict(_LABEL.findall(_m['labels'])), float(_m['value'])) for _m in _SERIES.finditer(_r.text)]
        if not _all and re.search(r'^go_', _r.text, re.MULTILINE):
            # -runtime-metrics answers here too. A proxy's counter appears with its first byte, so with no
            # counter of any there is no telling "nothing yet" from "not counted"
            return None
        _out = dict.fromkeys(STREAMS, 0.0)
        for _labels, _value in _all:
            if re.sub(r'\\(.)', lambda _m: '\n' if _m[1] == 'n' else _m[1], _labels.get('proxy', '')) == proxy \
                    and _labels.get('direction') in _out:
                _out[_labels['direction']] += _value       # more than one when it was made to listen elsewhere
        return _out

    # -- as a Backend

    def where(self) -> str:
        return self.url

    def watch(self, fault: Fault) -> Optional[Dict[str, float]]:
        return self.received(fault.proxy)

    def _since(self, fault: Fault, mark: Dict[str, float]) -> Optional[Dict[str, float]]:
        """The bytes of the connections that ended since `mark`: a connection is counted as it closes, for all its life."""
        _now = self.received(fault.proxy)
        if _now is None:
            return None
        if any(_now[_s] < mark[_s] for _s in STREAMS):
            return _now                                     # started again meanwhile: it counts from 0
        return {_s: _now[_s] - mark[_s] for _s in STREAMS}

    def hit(self, fault: Fault, mark: Optional[Dict[str, float]]) -> Hit:
        _ended = self._since(fault, mark) if mark is not None else None
        if _ended is None:
            return Hit(None, NO_METRICS)
        _all, _acted = sum(_ended.values()), _ended[fault.stream]
        if fault.kind == 'down':
            # it cut every connection there was; one refused since leaves no trace
            return Hit(True, '停用时切断了经过代理 {} 的连接（一共传过 {:g} 字节）'.format(fault.proxy, _all)) if _all else \
                Hit(None, '停用时没有连接开着；停用期间新来的连接直接被拒，没有记录')
        # a toxic acts on the bytes of its own stream; timeout closes the connection, whatever passed
        if not (_all if fault.kind == 'timeout' else _acted):
            return Hit(None, '故障期间没有连接经过代理 {} 并结束。Toxiproxy 在连接关闭时才计数，'
                             '一直开着的（连接池）看不见'.format(fault.proxy) if not _all else
                       '故障作用在{}上，而代理 {} 这期间结束的连接里只有另一个方向的 {:g} 字节'.format(
                           '应答' if fault.stream == 'downstream' else '请求', fault.proxy, _all))
        _said = '经过代理 {} 的连接在故障期间结束，一共传过 {:g} 字节'.format(fault.proxy, _all)
        if fault.toxicity < 1:
            return Hit(None, '{}；每条连接只有 {:g}% 的可能受影响，这几条受没受影响不知道'.format(_said, 100 * fault.toxicity))
        return Hit(True, _said)

    def hit_after(self, fault: Fault, mark: Optional[Dict[str, float]]) -> Optional[Hit]:
        """
        Once it is undone. A `timeout` closes the connections it held as it goes, and `reset_peer` those that
        carried anything: they are counted now, so none counted is none there was. A slowed connection is
        still open, and unseen. With `faults.cut_to_confirm` it is cut, once, to be counted.
        """
        if mark is None:
            return None
        _closes = fault.kind in ('timeout', 'reset_peer') and fault.toxicity >= 1
        _hit = self._counted(fault, mark, wait=_closes)
        if _hit.hit or fault.toxicity < 1:
            return _hit
        _none = Hit(False, '故障期间没有流量经过代理 {}'.format(fault.proxy))
        if _closes:
            return _hit if self._since(fault, mark) is None else _none
        if fault.kind == 'down':
            # what it cut was all there was: with not a byte counted, nothing ever went through this proxy
            _ever = self.received(fault.proxy)
            return Hit(False, '从 Toxiproxy 启动到现在，没有一个字节经过代理 {}：被测系统多半没有走它。先在没有故障时调通一次'
                       .format(fault.proxy)) if _ever is not None and not sum(_ever.values()) else _hit
        if _settings().get('cut_to_confirm') is not True or not self._cut(fault.proxy):
            return _hit
        self._counted(fault, mark, wait=True)
        _ended = self._since(fault, mark)
        if _ended is None or sum(_ended.values()):
            return Hit(None, '有连接开着，走代理 {}（撤销以后切断它们来确认）；故障期间用没用过不知道'.format(fault.proxy))
        return _none

    def _counted(self, fault: Fault, mark: Dict[str, float], wait: bool) -> Hit:
        """hit(), given a moment when connections have just been closed: they are counted as they go."""
        for _ in range(20 if wait else 1):                 # a second at most, and only while none is counted
            _hit = self.hit(fault, mark)
            if _hit.hit:
                break
            if wait:
                time.sleep(0.05)
        return _hit

    def _cut(self, name: str) -> bool:
        """Close every connection through a proxy, and let new ones in. Not one that a fault around this one disabled."""
        if not (self.proxies().get(name) or {}).get('enabled'):
            return False
        self.enable(name, False)
        self.enable(name, True)
        return True

    def apply(self, fault: Fault) -> None:
        _acts(fault)
        if fault.kind == 'down':
            # the proxy is disabled; a marker toxic records that it was us, so the
            # next run's cleanup knows to enable it again if this process dies
            self.add_toxic(Fault(fault.proxy, 'latency', {'latency': 0, 'jitter': 0}, name=fault.name))
            self.enable(fault.proxy, False)
        else:
            self.add_toxic(fault)

    def undo(self, fault: Fault) -> None:
        if fault.kind == 'down':
            self.enable(fault.proxy, True)
        self.remove_toxic(fault.proxy, fault.name)

    def clean(self) -> List[str]:
        """
        Remove every toxic named `ipandora-...` on every proxy, and enable again
        each proxy one of them marks as disabled by us.
        """
        _removed = []
        for _name, _proxy in sorted(self.proxies().items()):
            _ours = [_t for _t in (_proxy.get('toxics') or []) if str(_t.get('name', '')).startswith(PREFIX)]
            if _ours and not _proxy.get('enabled', True):
                self.enable(_name, True)
            for _toxic in _ours:
                self.remove_toxic(_name, _toxic['name'])
                _removed.append('{}/{}'.format(_name, _toxic['name']))
        return _removed


register('toxiproxy', Toxiproxy)


def _chaos_mesh():
    from ipandora.core.chaosmesh import ChaosMesh
    return ChaosMesh()


register('chaos-mesh', _chaos_mesh)


def _netem():
    from ipandora.core.netem import Netem
    return Netem()


register('netem', _netem)


# -- injecting ---------------------------------------------------------------------------------

def _evidence(fault: Fault, started: float, ended: Optional[float], via: str, backend_name: str) -> Dict[str, Any]:
    return {'kind': fault.kind, 'proxy': fault.proxy, 'target': fault.proxy, 'backend': backend_name,
            'stream': fault.stream, 'toxicity': fault.toxicity,
            'attributes': dict(fault.attributes), 'name': fault.name, 'description': fault.describe(),
            'started': started, 'ended': ended, 'via': via, 'hit': None, 'hit_why': '', 'missed': False}


def _asked(ask, *args):
    """What the backend answers about a hit: never a reason not to inject, or not to undo."""
    try:
        return ask(*args), ''
    except Exception as exc:  # noqa: BLE001 -- a backend of somebody else's too: said as "cannot tell"
        return None, '{}: {}'.format(type(exc).__name__, exc)[:200]


class _Open:
    """
    A fault in effect, and what the case running now is told of it. One injected by a module's fixture
    outlasts the case it began in: each case after it has a record of its own, and an answer for its own time.
    """

    def __init__(self, owner: Backend, fault: Fault, allow_miss: bool):
        from ipandora.core.evidence import recorder
        self.owner, self.fault, self.allow_miss = owner, fault, allow_miss
        self.first: Dict[str, Any] = {}
        self.record = self.first
        """The evidence of the case it began in, and of the one running now."""
        self.answer = Hit(None, '')
        self.level, self.fixture = recorder.level(), recorder.fixture.rsplit('::', 1)[-1]
        self.meant = True
        """Whether the case running now asked for it, or runs while another's fixture keeps it in effect."""

    def watch(self) -> None:
        self.mark, self.problem = _asked(self.owner.watch, self.fault) if hasattr(self.owner, 'watch') else (None, '')

    def ask(self) -> None:
        _hit, _problem = None, self.problem
        if not _problem and hasattr(self.owner, 'hit'):
            _hit, _problem = _asked(self.owner.hit, self.fault, self.mark)
        if not isinstance(_hit, Hit):
            _hit = Hit(None, '问不到：' + _problem if _problem else '这个后端不报告有没有流量经过')
        self.answer = _hit

    def ask_again(self) -> None:
        """Once it is undone, when it could not be told before."""
        if self.answer.hit is None and not self.problem and hasattr(self.owner, 'hit_after'):
            _hit, _ = _asked(self.owner.hit_after, self.fault, self.mark)
            self.answer = _hit if isinstance(_hit, Hit) else self.answer

    def note(self) -> None:
        _hit = self.answer
        self.record.update(hit=_hit.hit, hit_why=_hit.why, missed=_hit.hit is False and self.meant and not self.allow_miss)
        if self.record['missed']:
            from ipandora.core.assertion.check import gap
            from ipandora.core.evidence import add_checks
            add_checks([gap('故障打中了被测系统：{}'.format(self.record['description']), _hit.why)])


_OPEN: List[_Open] = []


def _open_here() -> List[_Open]:
    """Those of the cases of this run, not of a case that calls run() itself and is still going on."""
    from ipandora.core.evidence import recorder
    with _GUARD:
        return [_o for _o in _OPEN if _o.level == recorder.level()]


def case_began(fixtures) -> None:
    """A case begins (core/runner/plugin.py), using these fixtures: what is in effect already is in its evidence too."""
    from ipandora.core.evidence import recorder
    for _o in _open_here():
        _o.record = dict(_o.first, hit=None, hit_why='', missed=False)
        _o.meant = _o.fixture in fixtures
        recorder.add_fault(_o.record)
        _o.watch()


def case_ends() -> None:
    """It ends, and these faults do not: asked for its own time."""
    for _o in _open_here():
        _o.ask()
        _o.note()


_HELD = {}             # proxy -> [ResourceLock, depth]: the locks this process holds
_GUARD = threading.Lock()


class _Held:
    """
    The lock on one proxy, re-entrant within this process. Nested injected()
    blocks on the same proxy -- latency, then a reset on top -- are one case
    and one injector; with a plain file lock the inner block waited for the
    outer one until the resource timeout, then failed.
    """

    def __init__(self, proxy: str):
        self.proxy = proxy

    def acquire(self) -> None:
        with _GUARD:
            if self.proxy in _HELD:
                _HELD[self.proxy][1] += 1
                return
        from ipandora.core.runner.plugin import (_CASE_HOLDS, DEFAULT_RESOURCE_TIMEOUT, RESOURCE_TIMEOUT_VAR,
                                                 ResourceLock, lock_path)
        if lock_path('fault:{}'.format(self.proxy)) in _CASE_HOLDS:
            # the case declared it with @pytest.mark.resource: it has the lock already, and waited for itself
            with _GUARD:
                _HELD[self.proxy] = [None, 1]
            return
        try:
            _wait = float(os.environ.get(RESOURCE_TIMEOUT_VAR) or DEFAULT_RESOURCE_TIMEOUT)
        except ValueError:
            _wait = DEFAULT_RESOURCE_TIMEOUT
        _lock = ResourceLock(lock_path('fault:{}'.format(self.proxy)))
        if not _lock.acquire(_wait):
            raise TimeoutError('ipandora: gave up waiting for resource fault:{} after {:g}s: another case is '
                               'injecting faults into it'.format(self.proxy, _wait))
        with _GUARD:
            _HELD[self.proxy] = [_lock, 1]

    def release(self) -> None:
        with _GUARD:
            _entry = _HELD.get(self.proxy)
            if _entry is None:
                return
            _entry[1] -= 1
            if _entry[1] > 0:
                return
            del _HELD[self.proxy]
        if _entry[0] is not None:
            _entry[0].release()


def _lock(proxy: str) -> _Held:
    _held = _Held(proxy)
    _held.acquire()
    return _held


_ACTIVE: List[Dict[str, Any]] = []
"""
Faults in effect in this process, innermost last. Process-wide, not
per-thread: a fault on a proxy affects every connection through it,
including those concurrently() makes from its own threads.
"""

INJECTED_MARKER = 'ipandora: during injected fault'
"""Appended to a transport error raised while a fault is in effect (core/protocol/http/transport.py)."""


def active() -> List[Dict[str, Any]]:
    """The faults in effect in this process right now, innermost last."""
    with _GUARD:
        return list(_ACTIVE)


def during() -> str:
    """The marker for a transport error raised now, or '' when no fault is in effect."""
    _now = active()
    if not _now:
        return ''
    return ' ({}: {})'.format(INJECTED_MARKER, ', '.join(_f['description'] for _f in _now))


@contextlib.contextmanager
def injected(*faults: Fault, client: Optional[Backend] = None, allow_miss: bool = False) -> Iterator[List[Dict[str, Any]]]:
    """
    Inject `faults` for the duration of the block, then undo them -- also when
    the block raises. Yields the evidence records (one per fault). An undo
    that fails is raised after every other fault has been undone.

    Each fault goes to the backend it names (default toxiproxy); `client`
    is the backend for all of them instead. A fault naming a backend nobody
    registered is refused before anything is applied.

    A fault that nothing met -- the backend says so: `hit` in its record -- was
    not withstood by anybody: the case has a gap, and is no pass. `allow_miss`:
    that is fine here, the case is about a dependency that need not be asked.
    """
    if not faults:
        raise ValueError('injected() needs at least one fault')
    _require_allowed()
    from ipandora.core.evidence import recorder
    _backends: Dict[str, Backend] = {}
    for _fault in faults:
        if client is None and _fault.backend not in _backends:
            _backends[_fault.backend] = backend(_fault.backend)

    def _of(fault: Fault) -> Backend:
        return client if client is not None else _backends[fault.backend]
    _locks, _applied, _records, _opened = [], [], [], []
    try:
        for _target in sorted({_f.proxy for _f in faults}):
            _locks.append(_lock(_target))
        for _fault in faults:
            _fault.name = _fault.name or '{}-{}'.format(_TOKEN, next(_COUNTER))
            _o = _Open(_of(_fault), _fault, allow_miss)
            _o.watch()                                      # before: a proxy disabled cuts its connections at once
            _of(_fault).apply(_fault)
            _applied.append(_fault)
            _entry = _evidence(_fault, time.time(), None, _of(_fault).where(),
                               _of(_fault).name or _fault.backend)
            _records.append(_entry)
            recorder.add_fault(_entry)
            _o.first = _o.record = _entry
            _opened.append(_o)
            with _GUARD:
                _OPEN.append(_o)
        with _GUARD:
            _ACTIVE.extend(_records)
        yield _records
    finally:
        _errors = []
        # asked of all before any is undone: undoing one may start the counting of another again
        for _o in _opened:
            _o.ask()
        with _GUARD:
            _OPEN[:] = [_o for _o in _OPEN if not any(_o is _x for _x in _opened)]
        for _fault, _record, _o in reversed(list(zip(_applied, _records, _opened))):
            try:
                _of(_fault).undo(_fault)
            except BackendError as exc:
                _errors.append(str(exc))
            _record['ended'] = _o.record['ended'] = time.time()
        for _o in _opened:
            _o.ask_again()
            _o.note()
        with _GUARD:
            _ACTIVE[:] = [_r for _r in _ACTIVE if not any(_r is _x for _x in _records)]
        for _lock_held in reversed(_locks):
            _lock_held.release()
        if _errors:
            _cls = ToxiproxyError if all(isinstance(_of(_f), Toxiproxy) for _f in _applied) else BackendError
            raise _cls('could not undo every injected fault -- the next run removes what is left: '
                       + '; '.join(_errors))


def clean(client: Optional[Backend] = None) -> List[str]:
    """
    Remove every fault named `ipandora-...` that a backend still holds: on
    `client`, or on every backend this environment uses (configured()).
    Returns what it removed. For leftovers of a process that was killed while
    injecting. A backend shared by several concurrent runs loses their faults
    too: give each run its own.
    """
    if client is not None:
        return client.clean()
    _removed = []
    for _name in configured():
        _removed += backend(_name).clean()
    return _removed


def proxy(name: str, listen: str, upstream: str, client: Optional[Toxiproxy] = None) -> Dict[str, Any]:
    """Make sure the proxy `name` exists: listening on `listen`, forwarding to `upstream`."""
    _require_allowed()
    return (client or Toxiproxy()).proxy(name, listen, upstream)


__all__ = ['Fault', 'latency', 'bandwidth', 'timeout', 'reset_peer', 'slow_close', 'down', 'injected',
           'active', 'during', 'clean', 'proxy', 'allowed', 'Backend', 'BackendError', 'Hit', 'register', 'backend',
           'configured', 'Toxiproxy', 'ToxiproxyError', 'FaultsNotAllowed', 'PREFIX', 'INJECTED_MARKER']
