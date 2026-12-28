# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_hit.py
@Time  : 2026-12-28

A fault has to be hit to count (docs/design/decisions/36 §A4): what each backend answers, what a case
is when nothing met its fault, and faults that would do nothing. Against the real Toxiproxy:
test_faults.py, test/teststack/test_stack.py.
"""
import textwrap

import pytest
import requests

from ipandora.core import chaosmesh, faults, netem
from ipandora.core.evidence import recorder
from ipandora.core.report import build, to_html
from ipandora.core.report.model import Status
from ipandora.core.runner import run
from ipandora.core.triage import Category
from ipandora.core.triage.rules import INJECTED_MARKER, classify
from test.testfaults.test_backends import fault, platform  # noqa: F401 -- a fixture
from test.testfaults.test_faults import allowed, db, get, toxi, upstream  # noqa: F401 -- fixtures
from test.testfaults.test_netem import DB, docker  # noqa: F401 -- a fixture


@pytest.fixture
def case():
    recorder.begin('test_hit::case')
    yield lambda: recorder.current().checks
    recorder.end('test_hit::case')


# -- faults that would do nothing ------------------------------------------------------------------

@pytest.mark.parametrize('make,why', [
    (lambda: faults.latency('db', 0), 'nothing would be slower'), (lambda: faults.latency('db', 0.4), 'nothing would be slower'),
    (lambda: faults.latency('db', -5), 'less than 0'), (lambda: faults.latency('db', 5, jitter=-1), 'less than 0'),
    (lambda: faults.latency('db', 5, toxicity=0), 'above 0 and at most 1'), (lambda: faults.latency('db', 5, toxicity=30), 'not 30'),
    (lambda: faults.latency('db', 5, toxicity=1.5), 'not 1.5'), (lambda: faults.latency('db', 0), r"^faults.latency\('db'\): ms= is 0"),
    (lambda: faults.latency('db', 5, stream='up'), "downstream, upstream, not 'up'"),
    (lambda: faults.bandwidth('db', 0), 'no limit'), (lambda: faults.bandwidth('db', -1), 'less than 0'),
    (lambda: faults.slow_close('db', 0), 'nothing would be slower'), (lambda: faults.timeout('db', -1), 'less than 0'),
    (lambda: faults.reset_peer('db', -1), 'less than 0'), (lambda: faults.reset_peer('db', toxicity=0), 'above 0'),
    (lambda: chaosmesh.delay(chaosmesh.pods('a', 'b'), 0), 'more than 0'),
    (lambda: chaosmesh.delay(chaosmesh.pods('a', 'b'), 5, jitter=-1), 'at least 0'),
    (lambda: chaosmesh.pods('a', 'b', mode='fixed:0'), 'no pod is chosen'),
    (lambda: chaosmesh.pods('a', 'b', mode='fixed-percent:x'), 'above 0'),
    (lambda: netem.delay(DB, 0), 'more than 0'), (lambda: netem.loss(DB, 0), 'more than 0')])
def test_a_fault_that_would_do_nothing_is_refused(make, why):
    with pytest.raises(ValueError, match=why):
        make()


def test_what_may_be_zero():
    assert faults.latency('db', 0, jitter=20).attributes == {'latency': 0, 'jitter': 20}
    assert faults.bandwidth('db', 1).attributes == {'rate': 1} and faults.slow_close('db', 1).attributes == {'delay': 1}
    assert faults.timeout('db', 0) and faults.reset_peer('db', 0) and faults.latency('db', 1, toxicity=1)


def test_one_made_by_hand_is_refused_before_it_is_applied(db, allowed):  # noqa: F811
    with pytest.raises(ValueError, match='nothing would be slower'):
        with faults.injected(faults.Fault('db', 'latency', {'latency': 0})):
            pytest.fail('never got here')
    assert allowed.proxies['db'].toxics == [] and faults.active() == []


# -- what Toxiproxy answers --------------------------------------------------------------------------

def _met(fault_, *calls):
    with faults.injected(fault_) as _records:
        for _call in calls:
            try:
                _call()
            except requests.RequestException:
                pass
    return _records[0]['hit'], _records[0]['hit_why'], _records[0]['missed']


class TestToxiproxy:

    def test_passed_and_not_passed(self, db, allowed, case):  # noqa: F811
        allowed.metrics = 'proxy'
        assert _met(faults.latency('db', 1)) == (False, '故障期间没有流量经过代理 db', True)
        assert [(_c['kind'], _c['name'], _c['expr']) for _c in case()] == [
            ('gap', '故障打中了被测系统：latency(db, jitter=0, latency=1)', '故障期间没有流量经过代理 db')]
        _hit, _why, _missed = _met(faults.latency('db', 1), lambda: get(db))
        assert _hit is True and _why.startswith('代理 db 经过 ') and not _missed and len(case()) == 1
        # what went through before the fault met no fault
        assert _met(faults.latency('db', 1))[0] is False

    @pytest.mark.parametrize('metrics', [None, 'runtime'])
    def test_one_that_does_not_count_cannot_tell(self, db, allowed, case, metrics):  # noqa: F811
        allowed.metrics = metrics
        assert _met(faults.latency('db', 1), lambda: get(db)) == (None, faults.NO_METRICS, False)
        assert _met(faults.down('db')) == (None, '代理停用时连接直接被拒，没有记录；而且 ' + faults.NO_METRICS, False)
        assert not case()

    @pytest.mark.parametrize('made,up,down_,hit,why', [
        (faults.latency('db', 5), 0, 7, True, '代理 db 经过 7 字节'),
        (faults.latency('db', 5), 7, 0, False, '故障作用在应答上，而代理 db 只有另一个方向的 7 字节经过'),
        (faults.latency('db', 5, stream='upstream'), 7, 0, True, '代理 db 经过 7 字节'),
        (faults.latency('db', 5, stream='upstream'), 0, 7, False, '故障作用在请求上，而代理 db 只有另一个方向的 7 字节经过'),
        (faults.timeout('db'), 7, 0, False, '故障作用在应答上，而代理 db 只有另一个方向的 7 字节经过'),
        (faults.timeout('db', 5), 7, 0, True, '代理 db 经过 7 字节'),        # it closes the connection whatever passed
        (faults.reset_peer('db', 5), 7, 0, False, '故障作用在应答上，而代理 db 只有另一个方向的 7 字节经过'),
        (faults.bandwidth('db', 5), 0, 7, True, '代理 db 经过 7 字节'),
        (faults.latency('db', 5, toxicity=.3), 0, 7, None, '代理 db 经过 7 字节；每条连接只有 30% 的可能受影响，这几条受没受影响不知道'),
        (faults.latency('db', 5, toxicity=.3), 0, 0, False, '故障期间没有流量经过代理 db'),
        (faults.slow_close('db', 5), 0, 7, None, '代理 db 经过 7 字节；故障只在关闭连接时起作用，这期间关没关不知道'),
        (faults.slow_close('db', 5), 0, 0, False, '故障期间没有流量经过代理 db'),
        (faults.down('db'), 0, 0, None, '代理停用时连接直接被拒，没有记录；停用之前经过它 30 字节')])
    def test_each_fault(self, monkeypatch, made, up, down_, hit, why):
        _t = faults.Toxiproxy('http://127.0.0.1:1')
        monkeypatch.setattr(_t, 'received', lambda proxy: {'upstream': 10 + up, 'downstream': 20 + down_})
        assert _t.hit(made, {'upstream': 10, 'downstream': 20}) == faults.Hit(hit, why)
        if made.kind != 'down':
            assert _t.hit(made, None) == faults.Hit(None, faults.NO_METRICS)

    def test_a_proxy_nothing_ever_went_through(self, db, allowed, case):  # noqa: F811
        allowed.metrics = 'proxy'
        _hit, _why, _missed = _met(faults.down('db'))
        assert _hit is False and _missed and '从 Toxiproxy 启动到现在，没有一个字节经过这个代理' in _why
        get(db)
        assert _met(faults.down('db'))[0] is None

    @pytest.mark.parametrize('text,received', [
        ('', {'upstream': 0, 'downstream': 0}), ('go_goroutines 7\n', None),
        ('go_goroutines 7\ntoxiproxy_proxy_received_bytes_total{direction="upstream",proxy="x"} 1\n', {'upstream': 0, 'downstream': 0}),
        ('toxiproxy_proxy_received_bytes_total{direction="upstream",listener="a",proxy="db",upstream="u"} 1.5e+03\n'
         'toxiproxy_proxy_received_bytes_total{direction="upstream",listener="b",proxy="db",upstream="u"} 2\n'
         'toxiproxy_proxy_received_bytes_total{direction="downstream",listener="b",proxy="db2",upstream="u"} 9\n'
         'toxiproxy_proxy_sent_bytes_total{direction="downstream",listener="b",proxy="db",upstream="u"} 9\n',
         {'upstream': 1502, 'downstream': 0})])
    def test_reading_the_counters(self, monkeypatch, text, received):
        class _Answer:
            status_code = 200
        _Answer.text = text
        monkeypatch.setattr(requests, 'get', lambda *a, **k: _Answer)
        assert faults.Toxiproxy('http://x').received('db') == received

    def test_it_is_asked_directly_and_not_for_ever(self, db, allowed, monkeypatch):  # noqa: F811
        allowed.metrics = 'proxy'
        for _name in ('http_proxy', 'HTTP_PROXY', 'all_proxy'):
            monkeypatch.setenv(_name, 'http://127.0.0.1:9')
        monkeypatch.delenv('no_proxy', raising=False)
        monkeypatch.delenv('NO_PROXY', raising=False)
        assert faults.Toxiproxy().received('db') == {'upstream': 0, 'downstream': 0}
        assert faults.Toxiproxy().version() == 'fake-2.0' and 'db' in faults.Toxiproxy().proxies()
        _asked, _get = [], requests.get
        monkeypatch.setattr(requests, 'get', lambda *a, **k: _asked.append(k['timeout']) or _get(*a, **k))
        faults.Toxiproxy(timeout=2.5).received('db')
        assert _asked == [2.5]
        with pytest.raises(faults.ToxiproxyError, match=r'^Toxiproxy at http://127.0.0.1:9 is not reachable: '):
            faults.Toxiproxy('http://127.0.0.1:9', timeout=2).received('db')

    def test_a_name_with_quotes_in_it(self, monkeypatch):
        class _Answer:
            status_code = 200
            text = 'toxiproxy_proxy_received_bytes_total{direction="upstream",proxy="a \\"b\\" \\\\ c",x="}"} 4\n'
        monkeypatch.setattr(requests, 'get', lambda *a, **k: _Answer)
        assert faults.Toxiproxy('http://x').received('a "b" \\ c')['upstream'] == 4


# -- and the others -----------------------------------------------------------------------------------

class TestNetem:

    @pytest.mark.parametrize('made,before,after,hit,why', [
        (netem.delay(DB, 5), (1, 0, 0), (1, 0, 0), False, '故障期间容器 shop-db-1 没有发出任何包'),
        (netem.delay(DB, 5), (1, 0, 0), (4, 0, 0), True, '容器 shop-db-1 发出 3 个包'),
        (netem.delay(DB, 5), (1, 0, 0), (1, 0, 2), True, '容器 shop-db-1 发出 2 个包'),              # held still
        (netem.rate(DB, 5), (0, 0, 0), (4, 0, 0), True, '容器 shop-db-1 发出 4 个包'),
        (netem.loss(DB, 5), (0, 0, 0), (4, 0, 0), False, '容器 shop-db-1 发出 4 个包，一个也没有丢'),
        (netem.loss(DB, 100), (0, 0, 0), (0, 4, 0), True, '容器 shop-db-1 发出 4 个包，丢了 4 个'),
        (netem.corrupt(DB, 5), (0, 0, 0), (4, 0, 0), None, '容器 shop-db-1 发出 4 个包；5% 会受影响，tc 不说受影响的有几个'),
        (netem.duplicate(DB, 100), (0, 0, 0), (4, 0, 0), True, '容器 shop-db-1 发出 4 个包'),
        # the qdisc was made again: it counts from 0
        (netem.delay(DB, 5), (9, 0, 0), (2, 0, 0), True, '容器 shop-db-1 发出 2 个包'),
        (netem.delay(DB, 5), (9, 0, 0), (0, 0, 0), False, '故障期间容器 shop-db-1 没有发出任何包')])
    def test_by_the_packets_it_counted(self, docker, made, before, after, hit, why):  # noqa: F811
        def _set(packets, drops, qlen):
            docker.set(counters={'shop-db-1/eth0': {'packets': packets, 'drops': drops, 'qlen': qlen}})
        _set(*before)
        with faults.injected(made) as _records:
            _set(*after)
        assert (_records[0]['hit'], _records[0]['hit_why']) == (hit, why)

    @pytest.mark.parametrize('said', ['', 'qdisc netem 8001: root', '[]', '[{"kind": "noqueue"}]', '[{"kind": "netem"}]', '7'])
    def test_a_tc_that_does_not_count(self, docker, said):  # noqa: F811
        docker.set(counters={'shop-db-1/eth0': said})
        with faults.injected(netem.delay(DB, 5)) as _records:
            pass
        assert (_records[0]['hit'], _records[0]['hit_why']) == (None, 'tc 没有给出这个 qdisc 的计数')


def test_chaos_mesh_cannot_tell():
    _hit = chaosmesh.ChaosMesh({'context': 'x'}).hit(chaosmesh.pod_kill(chaosmesh.pods('a', 'b')), None)
    assert _hit.hit is None and '不报告有没有流量经过' in _hit.why


# -- what the framework makes of the answer -----------------------------------------------------------

class TestAnyBackend:

    def _record(self, backend, **kw):
        with faults.injected(fault('slow'), client=backend, **kw) as _records:
            pass
        return _records[0]

    def test_one_that_does_not_answer(self, platform):  # noqa: F811
        _r = self._record(platform)
        assert (_r['hit'], _r['hit_why'], _r['missed']) == (None, '这个后端不报告有没有流量经过', False)

        class _Duck:                                  # no Backend: the methods it needed before
            name = 'duck'
            where, apply, undo = (lambda self: 'pond'), (lambda self, f: None), (lambda self, f: None)
        assert self._record(_Duck())['hit_why'] == '这个后端不报告有没有流量经过'

    def test_asked_once_in_effect_and_before_it_is_undone(self, platform, monkeypatch):  # noqa: F811
        monkeypatch.setattr(platform, 'watch', lambda f: platform.log.append(('watch', f.kind)) or f.kind.upper(), raising=False)
        monkeypatch.setattr(platform, 'hit', lambda f, mark: platform.log.append(('hit', f.kind, mark)) or faults.Hit(True, 'x'))
        with faults.injected(fault('slow'), fault('lossy')):
            pass
        assert [_l[:2] for _l in platform.log] == [
            ('apply', 'slow'), ('watch', 'slow'), ('apply', 'lossy'), ('watch', 'lossy'),
            ('hit', 'slow'), ('hit', 'lossy'), ('undo', 'lossy'), ('undo', 'slow')]
        assert ('hit', 'slow', 'SLOW') in platform.log

    @pytest.mark.parametrize('name', ['watch', 'hit'])
    def test_a_question_that_fails_is_no_reason_not_to_undo(self, platform, monkeypatch, name):  # noqa: F811
        def _broken(*args):
            raise OSError('gone')
        monkeypatch.setattr(platform, name, _broken)
        _r = self._record(platform)
        assert (_r['hit'], _r['hit_why'], _r['missed']) == (None, '问不到：OSError: gone', False)
        assert not platform.held

    def test_an_answer_that_is_none(self, platform, monkeypatch):  # noqa: F811
        monkeypatch.setattr(platform, 'hit', lambda f, mark: True)
        assert self._record(platform)['hit'] is None                       # not a Hit: nothing is made of it

    def test_allow_miss(self, platform, monkeypatch, case):  # noqa: F811
        monkeypatch.setattr(platform, 'hit', lambda f, mark: faults.Hit(False, 'none'))
        _r = self._record(platform, allow_miss=True)
        assert (_r['hit'], _r['missed']) == (False, False) and not case()
        assert self._record(platform)['missed'] and len(case()) == 1

    def test_asked_when_the_case_fails_too(self, platform, monkeypatch, case):  # noqa: F811
        monkeypatch.setattr(platform, 'hit', lambda f, mark: faults.Hit(False, 'none'))
        with pytest.raises(AssertionError):
            with faults.injected(fault('slow')) as _records:
                raise AssertionError('x')
        assert _records[0]['missed']


SUITE = '''
    import pytest
    from ipandora.core import faults
    from ipandora.core.assertion import assert_all, that


    class Platform(faults.Backend):
        name = 'platform'
        def apply(self, fault): pass
        def undo(self, fault): pass
        def hit(self, fault, mark): return faults.Hit({'met': True, 'unmet': False}.get(fault.kind), 'counted')


    @pytest.fixture
    def under():
        def _run(kind, value=1, **kw):
            with faults.injected(faults.Fault('orders', kind), client=Platform(), **kw):
                assert_all(that(value) == 1)
        return _run

    def test_met(under): under('met')
    def test_unmet(under): under('unmet')
    def test_unknown(under): under('unknown')
    def test_need_not(under): under('unmet', allow_miss=True)
    def test_one_of_two(under):
        under('met')
        under('unmet')
    def test_fails(under): under('unmet', value=2)
'''


@pytest.fixture
def result(tmp_path, monkeypatch):
    monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': []})
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))
    (tmp_path / 'test_s.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
    return run(str(tmp_path / 'test_s.py'), persist=False, quiet=True, baseline='')


class TestTheCase:

    def test_one_whose_fault_nothing_met_is_no_pass(self, result):
        _report = build(result)
        _status = {_c.name: _c.status for _c in _report.cases}
        assert _status == {'test_met': Status.PASS, 'test_unmet': Status.GAP, 'test_unknown': Status.PASS,
                           'test_need_not': Status.PASS, 'test_one_of_two': Status.GAP, 'test_fails': Status.FAIL}
        assert '2 条用例注入的故障没有打中，没有验证到故障下的行为' in _report.verdict['sentence']
        assert '什么都没判' not in _report.verdict['sentence']              # they judged, without a fault
        assert _report.pass_rate_basis['passed'] == 3
        _unmet = next(_c for _c in _report.cases if _c.name == 'test_unmet')
        assert _unmet.message == ('通过了，但注入的故障没有打中：unmet(orders)。成立的判定都是在没有故障的情况下成立的')
        assert [_c.name for _c in result.missed_fault] == ['test_unmet', 'test_one_of_two'] and not result.gap_only
        assert '2 whose fault was never hit' in result.headline()
        assert result.summary()['missed_fault'] == [_c.nodeid for _c in result.missed_fault]

    def test_the_gate(self, result):
        _report = build(result)
        _report.cases = [_c for _c in _report.cases if _c.status != Status.FAIL]
        assert _report.verdict['releasable'] and _report.verdict['status'] == 'review'
        _report.gate_unverified = True
        assert not _report.verdict['releasable'] and _report.unjudged == '2 条用例注入的故障没有打中'

    def test_the_page_says_it(self, result):
        _html = to_html(build(result))
        for _said in ('unmet(orders)', '<b>没有打中</b>（counted）', '打中了（counted）', '打没打中无法确认（counted）',
                      '未覆盖：注入的故障没有打中', 'allow_miss=True'):
            assert _said in _html, _said

    def test_a_report_from_before(self, result):
        _report = build(result)
        for _c in _report.cases:
            for _f in _c.faults:
                for _k in ('hit', 'hit_why', 'missed'):
                    _f.pop(_k)
        assert '打中' not in to_html(_report).split('这条用例注入了故障', 1)[1].split('</div>', 1)[0]


class TestTriage:
    MISSED = {'description': 'latency(db)', 'hit': False}
    MET = {'description': 'down(mq)', 'hit': True}

    def test_a_failure_it_did_not_cause(self):
        _said = '用例注入的故障没有打中（latency(db)），失败不是它引起的'
        _transport = 'HttpConnectionError: GET https://x ({}: latency(db))'.format(INJECTED_MARKER)
        assert classify('t', 'failed', _transport, faults=[self.MET]).category == Category.INJECTED
        assert classify('t', 'failed', _transport, faults=[self.MISSED, self.MET]).category == Category.INJECTED
        _f = classify('t', 'failed', _transport, faults=[self.MISSED])
        assert _f.category == Category.ENVIRONMENT and _said in _f.reason
        _gone = classify('t', 'failed', 'McpServerGoneError: x ({}: latency(db))'.format(INJECTED_MARKER), faults=[self.MISSED])
        assert _gone.category != Category.INJECTED

    def test_a_timeout_names_only_what_was_met(self):
        _timeout = 'Failed: Timeout (>5.0s) from pytest-timeout.'
        assert 'latency' not in classify('t', 'failed', _timeout, faults=[self.MISSED, self.MET]).reason
        assert classify('t', 'failed', _timeout, faults=[self.MISSED]).category == Category.ENVIRONMENT
        assert classify('t', 'failed', _timeout, faults=[dict(self.MET, hit=None)]).category == Category.INJECTED
        assert classify('t', 'failed', _timeout, faults=[{'kind': 'drop'}]).category == Category.INJECTED    # an older report's

    def test_nothing_is_said_of_a_skip_or_without_a_miss(self):
        assert '打中' not in classify('t', 'skipped', 'no account', faults=[self.MISSED]).reason
        assert '打中' not in classify('t', 'failed', 'AssertionError: x', faults=[self.MET]).reason
        assert '打中' in classify('t', 'failed', 'AssertionError: x', faults=[self.MISSED]).reason


SHARED = '''
    import pytest
    from ipandora.core import faults
    from ipandora.core.assertion import assert_all, that
    from ipandora.core.runner import run

    PASSED = []


    class Platform(faults.Backend):
        """Counts what the cases send it, as a proxy does."""
        name = 'platform'
        def apply(self, fault): pass
        def undo(self, fault): pass
        def watch(self, fault): return len(PASSED)
        def hit(self, fault, mark): return faults.Hit(len(PASSED) > mark, '%d passed' % (len(PASSED) - mark))


    @pytest.fixture(scope='module')
    def slow():
        with faults.injected(faults.Fault('orders', 'slow'), client=Platform()):
            yield


    def test_before(): assert_all(that(1) == 1)
    def test_met(slow):
        PASSED.append(1)
        assert_all(that(1) == 1)
    def test_unmet(slow): assert_all(that(1) == 1)
    def test_beside(): assert_all(that(1) == 1)
    def test_runs_another(slow, tmp_path):
        PASSED.append(1)
        (tmp_path / 'test_in.py').write_text('def test_in():\\n    assert 1 + 1 == 2\\n')
        r = run(str(tmp_path / 'test_in.py'), persist=False, quiet=True, baseline='')
        assert_all(that([len(c.faults) for c in r.cases]) == [0])
    def test_met_last(slow):
        PASSED.append(1)
        assert_all(that(1) == 1)
'''


def test_a_fault_kept_in_effect_by_a_shared_fixture(tmp_path, monkeypatch):
    """Each case has an answer for its own time; one that only runs meanwhile is not held to it."""
    monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': []})
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))
    (tmp_path / 'test_s.py').write_text(textwrap.dedent(SHARED), encoding='utf-8')
    _report = build(run(str(tmp_path / 'test_s.py'), persist=False, quiet=True, baseline=''))
    assert {_c.name: (_c.status, [_f['hit_why'] for _f in _c.faults]) for _c in _report.cases} == {
        'test_before': (Status.PASS, []), 'test_met': (Status.PASS, ['1 passed']),
        'test_unmet': (Status.GAP, ['0 passed']), 'test_beside': (Status.PASS, ['0 passed']),
        'test_runs_another': (Status.PASS, ['1 passed']), 'test_met_last': (Status.PASS, ['1 passed'])}, \
        [_c.message for _c in _report.cases]
    assert [_c.faults[0]['ended'] is not None for _c in _report.cases if _c.faults] == [False, False, False, False, True]
    assert faults.active() == [] and faults._OPEN == []
