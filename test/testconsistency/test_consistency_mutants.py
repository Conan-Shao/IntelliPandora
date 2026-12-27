# -*- coding: utf-8 -*-
"""
@File  : test_consistency_mutants.py
@Time  : 2026-12-27

core/consistency.py, read exactly: the history a checker is given, the command
that runs it, and the judgement its answer becomes. The checker is a stand-in;
test_consistency.py runs the real elle-cli.
Written with the measured mutation suite (docs/design/decisions/35 §A4).
"""
import hashlib
import os
import subprocess
import threading
from types import SimpleNamespace as NS

import pytest

from ipandora.core import consistency as cc, faults
from ipandora.core.assertion.check import Kind
from ipandora.core.assertion.visual import ARTIFACTS_VAR
from ipandora.core.evidence import recorder
from ipandora.core.schedule.runtime import Runtime

K = cc.K


@pytest.fixture(autouse=True)
def case(tmp_path, monkeypatch):
    monkeypatch.setenv(ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    recorder.begin('t.py::test_a[é]')
    yield recorder.current()
    recorder.end('t.py::test_a[é]')


@pytest.fixture
def elle(monkeypatch):
    """The checker's answer (`answer`, `error`, `code`), and what it was run with (`runs`)."""
    _e = NS(answer='{"valid?": true}', error='', code=0, runs=[], late=False)

    def _run(cmd, **kwargs):
        with open(cmd[-1], encoding='utf-8') as _f:
            _e.runs.append((cmd, kwargs, _f.read()))
        if _e.late:
            raise subprocess.TimeoutExpired(cmd, 1)
        return NS(stdout=_e.answer, stderr=_e.error, returncode=_e.code)
    monkeypatch.setattr(cc.subprocess, 'run', _run)
    monkeypatch.setattr(cc, 'checker', lambda: ('/java', '/elle.jar'))
    return _e


def history(*ops):
    """Each (type, f, value[, process]) as recorded."""
    _h = cc.History()
    for _i, _op in enumerate(ops):
        _h.ops.append({'process': _op[3] if len(_op) > 3 else 0, 'type': K(_op[0]), 'f': K(_op[1]), 'value': _op[2], 'time': _i})
    return _h


READ = (('invoke', 'write', 1), ('ok', 'write', 1), ('invoke', 'read', None), ('ok', 'read', 1))


def said(check):
    return check.name, check.ok, check.kind, check.src, check.expr, check.claim


class TestEdn:

    def test_values(self):
        assert cc.edn({'a': None, K('b'): [True, False, 1, 1.5, 'x"é'], 'c': (K('r'), {})}) == (
            '{:a nil, :b [true false 1 1.5 "x\\"é"], :c [:r {}]}')
        assert cc.append('k', 1) == [K('append'), 'k', 1] and cc.edn(cc.append('k', 1)) == '[:append "k" 1]'
        assert cc.edn(cc.read('k')) == '[:r "k" nil]' and cc.edn(cc.read(1, 2)) == '[:r 1 2]' and cc.edn(cc.write(1, 2)) == '[:w 1 2]'

    @pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf')])
    def test_a_number_no_checker_can_add(self, value):
        with pytest.raises(ValueError, match='^a history value must be a finite number, not (nan|inf|-inf)$'):
            cc.edn(value)

    def test_what_cannot_be_written(self):
        with pytest.raises(TypeError, match="^cannot write 'set' as EDN$"):
            cc.edn({1})
        with pytest.raises(ValueError) as _e:
            K('add one')
        assert str(_e.value) == ("'add one' cannot be an EDN keyword: letters, digits and - _ . * + ! ? < > = only, starting "
                                 'with a letter')


class TestRecording:

    def _ops(self, h):
        return [tuple(_op.get(_k) for _k in ('process', 'type', 'f', 'value', 'error')) for _op in h.ops]

    def test_what_happened_to_each(self):
        _h = cc.History()
        assert _h.call('a', 1, lambda: 7) == 7
        _h.call('b', 2, lambda: 7, ok=lambda r: r == 7, result=lambda r: r + 1)
        _h.call('c', 3, lambda: 7, ok=lambda r: True, fail=lambda r: r == 7)
        _h.call('d', 4, lambda: 7, ok=lambda r: False, fail=lambda r: False)
        with pytest.raises(OSError):
            _h.call('e', 5, lambda: (_ for _ in ()).throw(OSError('x' * 300)))
        _h.call('f', 6, lambda: 7)
        assert self._ops(_h) == [
            (0, 'invoke', 'a', 1, None), (0, 'ok', 'a', 1, None), (0, 'invoke', 'b', 2, None), (0, 'ok', 'b', 8, None),
            (0, 'invoke', 'c', 3, None), (0, 'fail', 'c', 3, None), (0, 'invoke', 'd', 4, None), (0, 'info', 'd', 4, None),
            (1, 'invoke', 'e', 5, None), (1, 'info', 'e', 5, ('OSError: ' + 'x' * 300)[:200]),
            (2, 'invoke', 'f', 6, None), (2, 'ok', 'f', 6, None)]              # an unknown end: a new process after it
        assert all(isinstance(_op['type'], K) and isinstance(_op['f'], K) for _op in _h.ops)
        _times = [_op['time'] for _op in _h.ops]
        assert _times == sorted(_times) and 0 <= _times[0] < 10 ** 10

    def test_a_process_for_each_thread(self):
        _h = cc.History()
        _h.call('a', 1, lambda: 1)
        _t = threading.Thread(target=lambda: _h.call('b', 1, lambda: 1))
        _t.start()
        _t.join()
        _h.call('c', 1, lambda: 1)
        assert [_op['process'] for _op in _h.ops] == [0, 0, 1, 1, 0, 0]

    def test_a_value_that_cannot_be_written_is_refused_before_it_runs(self):
        _ran, _h = [], cc.History()
        with pytest.raises(TypeError):
            _h.call('a', {1}, lambda: _ran.append(1))
        assert _ran == [] == _h.ops

    def test_the_faults_in_effect(self, monkeypatch):
        _h = cc.History()
        monkeypatch.setattr(faults, 'active', lambda: [{'description': 'slow'}, {'description': 'cut'}])
        _h.call('a', 1, lambda: 1)
        monkeypatch.setattr(faults, 'active', lambda: [])
        _h.call('b', 1, lambda: 1)
        assert [_op.get('faults') for _op in _h.ops] == [['slow', 'cut']] * 2 + [None] * 2

    def test_written(self, tmp_path):
        _h = history(('invoke', 'a', 'é'), ('ok', 'a', None))
        _text = '{:process 0, :type :invoke, :f :a, :value "é", :time 0}\n{:process 0, :type :ok, :f :a, :value nil, :time 1}\n'
        assert _h.to_edn() == _text and _h.save(str(tmp_path / 'h')) == str(tmp_path / 'h')
        assert (tmp_path / 'h').read_text(encoding='utf-8') == _text


class TestTheVerdict:

    def test_consistent(self, elle, case, tmp_path):
        _h = history(*READ)
        assert said(_h.check('set')) == ('历史符合 set 模型', True, Kind.ASSERT, 'consistency', '2 个操作，检查器判定一致',
                                         'history consistent under set')
        _cmd, _kwargs, _text = elle.runs[0]
        assert _cmd[:-1] == ['/java', '-jar', '/elle.jar', '--model', 'set', '--output', 'json'] and _text == _h.to_edn()
        _cwd = _kwargs.pop('cwd')
        assert _kwargs == {'capture_output': True, 'text': True, 'timeout': 300}
        assert _cmd[-1] == os.path.join(_cwd, 'history.edn') and os.path.basename(_cwd).startswith('ipandora-history-')
        assert not os.path.exists(_cwd) and _h.result == {'valid?': True}
        assert [(_a['kind'], _a['group']) for _a in case.artifacts] == [('history', 'set'), ('checker-result', 'set')]

    def test_what_it_is_told_to_look_for(self, elle):
        _c = history(*READ).check('rw-register', ['serializable', 'snapshot-isolation'], ['G0', 'G1c'], timeout=9)
        assert elle.runs[0][0][7:-1] == ['--consistency-models', 'serializable', '--consistency-models', 'snapshot-isolation',
                                         '--anomalies', 'G0', '--anomalies', 'G1c'] and elle.runs[0][1]['timeout'] == 9
        assert (_c.name, _c.claim) == ('历史符合 rw-register 模型（serializable、snapshot-isolation）',
                                       'history consistent under rw-register serializable,snapshot-isolation')

    def test_inconsistent_and_undecided(self, elle):
        elle.answer = 'WARN x\n{"valid?": false, "errors": [[1, 5, 3]]}'
        assert said(history(*READ).check('counter'))[1:] == (
            False, Kind.ASSERT, 'consistency', '读到 5，按已确认的操作应在 1 到 3 之间', 'history consistent under counter')
        elle.answer = '{"valid?": "unknown"}'
        _c = history(*READ).check('counter')
        assert (_c.name, _c.kind, _c.src, _c.expr) == ('历史符合 counter 模型', Kind.GAP, 'consistency', '检查器无法判定（unknown）')

    def test_no_answer(self, elle, case):
        elle.late = True
        _c = history(*READ).check('counter', timeout=1.5)
        assert (_c.name, _c.kind, _c.src, _c.expr) == ('历史符合 counter 模型', Kind.GAP, 'consistency',
                                                       '检查器 1.5 秒内没有给出结论，无法判定')
        assert [_a['kind'] for _a in case.artifacts] == ['history'] and not os.path.exists(elle.runs[0][1]['cwd'])
        elle.late, elle.answer, elle.error, elle.code = False, 'out', ' ' + 'e' * 600 + ' ', 3
        with pytest.raises(RuntimeError) as _e:
            history(*READ).check('counter')
        assert str(_e.value) == 'elle-cli gave no result (exit 3): ' + 'e' * 500
        elle.error = ''
        with pytest.raises(RuntimeError, match=r': out$'):
            history(*READ).check('counter')

    def test_a_model_it_does_not_have(self, elle):
        with pytest.raises(ValueError, match="^unknown model 'x'; one of cas-register, mutex, rw-register, "):
            history().check('x')

    def test_nothing_to_check(self, elle):
        """
        The checkers call a history in which nothing took effect valid, and one nobody read from: a service
        a fault had taken down whole was judged consistent (35 §A4).
        """
        assert said(history().check('set')) == ('历史符合 set 模型', False, Kind.ASSERT, 'consistency', '历史是空的：没有记录任何操作',
                                                'history consistent under set')
        _h = history(('invoke', 'write', 1), ('info', 'write', 1), ('invoke', 'write', 1), ('fail', 'write', 1))
        _h.ops[0]['faults'] = ['down']
        assert said(_h.check('set', ['m'])) == (
            '历史符合 set 模型（m）', False, Kind.ASSERT, 'consistency',
            '2 个操作没有一个确认成功，没有可以核对的结果；其中 1 个操作发生在注入的故障期间（down）', 'history consistent under set m')
        assert elle.runs == []
        _h = history(*READ[:2])
        _h.ops[0]['faults'] = ['down']
        _c = _h.check('set')
        assert (_c.name, _c.kind, _c.src, _c.expr) == (
            '历史符合 set 模型', Kind.GAP, 'consistency',
            '1 个操作里没有一个读到值，检查器没有东西可以核对：写完要读回来；其中 1 个操作发生在注入的故障期间（down）')
        elle.answer = '{"valid?": false}'
        assert history(*READ[:2]).check('set').kind == Kind.ASSERT         # what it did find is never a gap

    def test_what_counts_as_read_is_the_models(self, elle):
        _c = history(('invoke', 'acquire', None), ('ok', 'acquire', None)).check('mutex')
        assert (_c.ok, _c.kind) == (True, Kind.ASSERT)                      # a lock taken is what a mutex is judged by
        _c = history(('invoke', 'read', None), ('ok', 'read', None)).check('cas-register')
        assert _c.kind == Kind.GAP and '写完要读回来；1 个读到空值（None）' in _c.expr

    @pytest.mark.parametrize('model, op, seen', [
        ('mutex', ('ok', 'acquire', None), True), ('set', ('ok', 'acquire', None), False), ('set', ('ok', 'read', None), False),
        ('set', ('ok', 'read', []), True), ('cas-register', ('ok', 'cas', [1, 2]), True), ('set', ('ok', 'write', [1, 2]), False),
        ('set', ('info', 'read', 1), False), ('rw-register', ('ok', 'txn', [['r', 1, 2]]), True),
        ('rw-register', ('ok', 'txn', (('w', 1, 2), ('read', 1, 0))), True), ('rw-register', ('ok', 'txn', [['r', 1, None]]), False),
        ('rw-register', ('ok', 'txn', [['w', 1, 2]]), False), ('rw-register', ('ok', 'txn', [['r', 1], 'r12']), False)])
    def test_whether_anything_was_read(self, model, op, seen):
        assert history(op)._observed(model) is seen

    def test_faults_and_reads_of_nothing_are_said(self, elle):
        _h = history(('invoke', 'write', 1, 0), ('invoke', 'read', None, 1), ('ok', 'write', 1, 0), ('ok', 'read', None, 1),
                     ('invoke', 'read', None, 0), ('ok', 'read', 1, 0), ('info', 'x', 1, 9))
        assert _h._under_faults() == '' and _h._unjudged('counter') == ''
        _h.ops[2]['faults'], _h.ops[3]['faults'], _h.ops[1]['faults'] = ['b'], ['a', 'b'], ['a']
        assert _h._under_faults() == '；其中 2 个操作发生在注入的故障期间（a、b）'
        _blind = '；1 个读到空值（None），检查器不据此判定：先把初始值写进历史'
        assert _h._unjudged('mutex') == _blind and history(*READ)._unjudged('mutex') == ''
        assert _h.check('cas-register').expr == '3 个操作，检查器判定一致' + _blind + _h._under_faults()
        for _answer in ('{"valid?": false}', '{"valid?": 1}'):
            elle.answer = _answer
            assert _h.check('cas-register').expr.endswith(_h._under_faults())


class TestTheEvidence:

    def test_its_files(self, elle, case, tmp_path):
        elle.answer = '{"valid?": true, "é": {"token": "abc"}}'
        _h = history(('invoke', 'write', {'token': 'abc', 'n': (1, 'Bearer abcdefghijklmnop')}), ('ok', 'read', 1))
        _h.check('set', ['m'])
        _edn, _json = case.artifacts
        assert os.path.dirname(_edn['path']) == str(tmp_path / 'artifacts')
        assert cc.re.match(r'^t\.py_test_a_-set-[0-9a-f]{8}\.edn$', os.path.basename(_edn['path']).replace('__', '_'))
        assert _edn == {'kind': 'history', 'group': 'set', 'path': _edn['path'], 'command':
                        'java -jar elle-cli-0.1.11-standalone.jar --model set --consistency-models m "{}"'.format(_edn['path'])}
        assert _json == {'kind': 'checker-result', 'group': 'set', 'path': _edn['path'][:-4] + '.json'}
        with open(_edn['path'], encoding='utf-8') as _f:
            _text = _f.read()
        assert _text.startswith('{:process 0, :type :invoke, :f :write, :value {:token "') and _text.count('\n') == 2
        assert 'abc' not in _text and ':type :ok, :f :read, :value 1, ' in _text and ', :n [1 "***' in _text
        with open(_json['path'], encoding='utf-8') as _f:
            _text = _f.read()
        assert _text.startswith('{\n "valid?": true,\n "é": {') and 'abc' not in _text

    def test_none_outside_a_case_and_a_full_disk_is_not_an_error(self, elle, case, monkeypatch, caplog):
        monkeypatch.setattr(cc.History, '_write_evidence', lambda *a: (_ for _ in ()).throw(OSError('full')))
        assert history(*READ).check('set') and case.artifacts == []
        assert caplog.messages == ['could not keep the history of t.py::test_a[é] as evidence: full']
        recorder.end('t.py::test_a[é]')
        assert history(*READ).check('set') and len(caplog.messages) == 1

    def test_where_without_a_run(self, elle, case, monkeypatch, tmp_path):
        monkeypatch.delenv(ARTIFACTS_VAR)
        monkeypatch.setattr(cc.tempfile, 'gettempdir', lambda: str(tmp_path / 'tmp'))
        history(*READ)._keep('set', [], None)
        history(*READ)._keep('set', [], None)               # the folder is there already
        assert {os.path.dirname(_a['path']) for _a in case.artifacts} == {str(tmp_path / 'tmp' / 'ipandora-histories')}


class TestTheCounterexample:

    @pytest.mark.parametrize('result, text', [
        ({'anomaly-types': ['G0', 'G1']}, '异常：G0、G1'), ({'anomaly-types': ['G0'], 'not': ['a', 'b']}, '异常：G0；不满足 a、b'),
        ({'final-paths': [[{}, {'op': {'process': 1, 'f': 'read', 'value': 2}, 'model': {'msg': 'm'}}]]},
         '没有任何顺序能解释这个操作：进程 1 的 read 2（m）'),
        ({'final-paths': [[{'op': {'process': 1, 'f': 'read', 'value': 2, 'faults': ['a', 'b']}}]]},
         '没有任何顺序能解释这个操作：进程 1 的 read 2（），它完成时故障正在生效：a、b'),
        ({'final-paths': [[{}]]}, '没有任何顺序能解释这个操作：进程 None 的 None None（）'),
        ({'final-paths': [[]], 'errors': [[1, 2, 3], [4, 5, 6], [7, 8, 9], [0, 0, 0]]},
         '；'.join('读到 {}，按已确认的操作应在 {} 到 {} 之间'.format(*_v) for _v in ((2, 1, 3), (5, 4, 6), (8, 7, 9)))),
        ({'errors': [[1, 2]]}, '不一致的读：[[1, 2]]'), ({'errors': ['abc']}, "不一致的读：['abc']"),
        ({'lost': [1]}, '丢失 [1]，多出 None'), ({'unexpected': [2]}, '丢失 None，多出 [2]'), ({'x': 1}, "检查器判定不一致：{'x': 1}")])
    def test_in_a_sentence(self, result, text):
        assert cc.counterexample(result) == text

    @pytest.mark.parametrize('result', [{'anomaly-types': ['G' * 900]}, {'final-paths': [[{'model': {'msg': 'm' * 900}}]]},
                                        {'errors': [['1' * 900, 1, 1]]}])
    def test_not_longer_than_asked(self, result):
        assert len(cc.counterexample(result)) == 400 and len(cc.counterexample(result, 50)) == 50

    def test_an_answer(self):
        assert cc._parse(None) is None is cc._parse('none') and cc._parse('{') is None and cc._parse('x {"a": 1}') == {'a': 1}
        assert cc._parse('{"a": 1}') == {'a': 1}


class TestTheChecker:

    @pytest.fixture
    def tools(self, tmp_path, monkeypatch):
        """Files by name, a `java` that says its version is its content; no setting and no variable is set."""
        def _make(name, content):
            _p = tmp_path / name / 'bin' / 'java' if name.startswith('home') else tmp_path / name
            _p.parent.mkdir(parents=True, exist_ok=True)
            _p.write_text(content)
            return str(_p)
        for _v in ('ELLE_CLI_JAR', 'IPANDORA_JAVA', 'JAVA_HOME_21_X64', 'JAVA_HOME'):
            monkeypatch.delenv(_v, raising=False)
        monkeypatch.setattr(cc, '_java_version', lambda java: int(open(java).read()))
        monkeypatch.setattr(cc.shutil, 'which', lambda name: _make(name, '20'))
        monkeypatch.setattr(cc, '_VERIFIED', {})

        def _require(*checks):
            # the real one skips the case: a test of what was found would be skipped too, not failed
            assert all(checks), [_c.name for _c in checks if not _c]
        monkeypatch.setattr('ipandora.core.assertion.require', _require)
        _settings = {}
        monkeypatch.setattr(Runtime, 'settings', {'consistency': _settings})
        return NS(make=_make, settings=_settings, home=str(tmp_path))

    def test_which(self, tools, monkeypatch):
        _jar = tools.make('elle.jar', 'jar')
        tools.settings['elle_cli_sha256'] = hashlib.sha256(b'jar').hexdigest().upper()
        monkeypatch.setenv('ELLE_CLI_JAR', _jar)
        _found = []
        for _set in (lambda: monkeypatch.setattr(cc.shutil, 'which', lambda name: tools.make(name, '21')),
                     lambda: monkeypatch.setenv('JAVA_HOME', os.path.dirname(os.path.dirname(tools.make('home', '21')))),
                     lambda: monkeypatch.setenv('JAVA_HOME_21_X64', os.path.dirname(os.path.dirname(tools.make('home21', '21')))),
                     lambda: monkeypatch.setenv('IPANDORA_JAVA', tools.make('env', '22')),
                     lambda: tools.settings.update(java=tools.make('conf', '25'))):
            _set()
            _java, _j = cc.checker()
            assert _j == _jar
            _found.append(os.path.relpath(_java, tools.home))
        assert _found == ['java', 'home/bin/java', 'home21/bin/java', 'env', 'conf']
        tools.make('conf', '20')
        tools.settings['elle_cli'] = tools.make('other.jar', 'jar')
        assert cc.checker() == (tools.make('env', '22'), tools.settings['elle_cli'])

    def test_what_is_missing(self, tools, monkeypatch):
        _asked = []
        monkeypatch.setattr('ipandora.core.assertion.require', lambda *c: _asked.extend(c) or pytest.skip('x'))
        for _jar in ('', '/no/such.jar'):
            monkeypatch.setenv('ELLE_CLI_JAR', _jar)
            with pytest.raises(pytest.skip.Exception):
                cc.checker()
        assert [(_c.name, _c.ok, _c.expr) for _c in _asked] == [
            ('有 Java 21+', False, '一致性检查器（elle-cli）需要 Java 21 或更新的版本；没有找到。设置 IPANDORA_JAVA 或 consistency.java'),
            ('有一致性检查器 elle-cli', False, '设置 ELLE_CLI_JAR 或 consistency.elle_cli 指向 elle-cli-0.1.11-standalone.jar（'
             'https://github.com/ligurio/elle-cli/releases/download/0.1.11/elle-cli-bin-0.1.11.zip）')] * 2

    def test_another_build_is_refused(self, tools, monkeypatch):
        monkeypatch.setenv('IPANDORA_JAVA', tools.make('env', '22'))
        _jar = tools.make('elle.jar', 'jar')
        monkeypatch.setenv('ELLE_CLI_JAR', _jar)
        _sha = hashlib.sha256(b'jar').hexdigest()
        with pytest.raises(RuntimeError) as _e:
            cc.checker()
        assert str(_e.value) == ('{} has SHA-256 {}, not the admitted {}: refusing to run it. A different build needs its own '
                                 'admission and `consistency.elle_cli_sha256`'.format(_jar, _sha, cc.ELLE_CLI_SHA256))
        tools.settings['elle_cli_sha256'] = _sha
        assert cc.checker()[1] == _jar and list(cc._VERIFIED.values()) == [_sha]
        tools.make('elle.jar', 'swapped')
        with pytest.raises(RuntimeError, match='refusing to run it'):
            cc.checker()

    def test_the_version_of_java(self, monkeypatch):
        _runs = []

        def _run(answer):
            def _r(cmd, **kwargs):
                _runs.append((cmd, kwargs))
                if isinstance(answer, Exception):
                    raise answer
                return NS(stderr=answer[0], stdout=answer[1])
            monkeypatch.setattr(cc.subprocess, 'run', _r)
            return cc._java_version('/j')
        assert _run(('openjdk version "21.0.4"', '')) == 21 and _run(('', 'java version "17"')) == 17 and _run(('x', 'y')) == 0
        assert _run(OSError()) == 0 == _run(subprocess.TimeoutExpired('x', 1))
        assert _runs[0] == (['/j', '-version'], {'capture_output': True, 'text': True, 'timeout': 30})

    def test_without_settings(self, monkeypatch):
        monkeypatch.setattr(Runtime, 'settings', {})
        assert cc._settings() == {}
