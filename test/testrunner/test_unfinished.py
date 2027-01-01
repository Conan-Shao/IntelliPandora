# -*- coding: utf-8 -*-
"""
@File  : test_unfinished.py
@Time  : 2026-12-29

A run that ends halfway is never green (docs/design/decisions/37 §A1): what a
case, the code it calls, the kernel or a person can do to the process that
runs the cases, and what the command says then -- its exit code, the report,
what did not run. The command itself in the first half, as a shell calls it;
what it is made of in the second.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from ipandora.core.report import build, to_html
from ipandora.core.report.builder import build_from_dict
from ipandora.core.report.junit import to_junit
from ipandora.core.report.merge import merge
from ipandora.core.runner import inventory, progress, run, store
from ipandora.core.runner.result import CaseResult, RunResult
from ipandora.core.triage import Category, Confidence
from ipandora.core.triage.rules import classify
from ipandora.run import watch
from ipandora.utils import journal

posix = pytest.mark.skipif(not hasattr(os, 'fork'), reason='watched by a parent process where there is fork()')

HEAD = '''\
import ctypes, os, signal, sys, threading, time
import pytest
from ipandora.core.assertion import that


def test_1():
    assert that(1) == 1


'''
TAIL = '''


def test_3():
    assert that(1) == 1


def test_4():
    assert that(1) == 1
'''


@pytest.fixture
def suite(tmp_path):
    """suite(body, *options) -> (exit code, what it printed, its report.json); `test_2` is `body`."""
    (tmp_path / 'tests').mkdir()
    _env = dict(os.environ, HOME=str(tmp_path / 'home'), IPANDORA_RUNS_DIR=str(tmp_path / 'runs'), TMPDIR=str(tmp_path / 'tmp'),
                IPANDORA_REPORTS_DIR=str(tmp_path / 'reports'))
    _env.pop(watch.OFF_VAR, None)
    (tmp_path / 'tmp').mkdir()

    def _start(body, *options, **env):
        _text = HEAD + textwrap.dedent(body) + TAIL if 'WHOLE' not in body else textwrap.dedent(body)
        (tmp_path / 'tests' / 'test_a.py').write_text(_text)
        return subprocess.Popen([sys.executable, '-m', 'ipandora.run', 'run', 'tests', *options], cwd=str(tmp_path),
                                env=dict(_env, **env), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)

    def _run(body, *options, **env):
        _p = _start(body, *options, **env)
        _out = _p.communicate(timeout=120)[0]
        _reports = sorted((tmp_path / 'reports').glob('run-*/report.json'))
        assert not list((tmp_path / 'tmp').glob('ipandora-run-*'))           # the journal holds evidence
        return _p.returncode, _out, json.loads(_reports[-1].read_text()) if _reports else None
    _run.start, _run.path = _start, tmp_path
    return _run


def _cases(report):
    return {_c['nodeid'].split('::')[-1]: _c for _c in report['cases']}


@posix
class TestTheCommand:

    @pytest.mark.parametrize('body, why, category', [
        ('def test_2():\n    ctypes.CDLL(None)._exit(0)\n', '进程以退出码 0 提前结束', Category.HARNESS),
        ('def test_2():\n    ctypes.CDLL(None)._exit(7)\n', '进程以退出码 7 提前结束', Category.HARNESS),
        ('def test_2():\n    os.kill(os.getpid(), signal.SIGKILL)\n', '进程被 SIGKILL 结束', Category.ENVIRONMENT),
        ('def test_2():\n    ctypes.string_at(0)\n', '进程被 SIGSEGV 结束', Category.UNKNOWN),
        ('def test_2():\n    threading.Thread(target=os._exit, args=(0,)).start()\n    time.sleep(20)\n', '进程以退出码 0 提前结束',
         Category.HARNESS),
        ('@pytest.fixture\ndef gone():\n    yield\n    ctypes.CDLL(None)._exit(0)\n\n\ndef test_2(gone):\n    pass\n',
         '进程以退出码 0 提前结束', Category.HARNESS)],
        ids=['C exit 0', 'C exit 7', 'SIGKILL', 'segmentation fault', 'another thread', 'a teardown'])
    def test_the_process_that_ran_the_cases_is_gone(self, suite, body, why, category):
        """Exit code 0 and no report, for the first of them: green."""
        _code, _out, _report = suite(body)
        assert _code == 1 and '没有做完就结束了' in _out and '没有跑完：' + why in _out
        assert _report['verdict']['status'] == 'fail' and not _report['ok']
        assert _report['verdict']['sentence'].startswith('没有跑完，还有 2 条用例没有运行；1 条用例失败')
        assert _report['unfinished']['why'].startswith(why) and _report['unfinished']['not_run'] == 2
        assert _report['unfinished']['cases'] == ['tests/test_a.py::test_3', 'tests/test_a.py::test_4']
        _found = _cases(_report)
        assert list(_found) == ['test_1', 'test_2'] and _found['test_1']['status'] == 'PASS' and _found['test_1']['checks_passed'] == 1
        assert _found['test_2']['status'] == 'ERROR' and _found['test_2']['message'].startswith('这条用例运行的时候，' + why)
        assert _found['test_2']['category'] == category

    @pytest.mark.parametrize('body', ['def test_2():\n    ctypes.CDLL(None)._exit(0)\n', 'def test_2():\n    ctypes.string_at(0)\n'])
    def test_a_worker_is_gone(self, suite, body):
        pytest.importorskip('xdist')
        _code, _out, _report = suite(body, '-w', '2')
        _found = _cases(_report)
        assert _code == 1 and sorted(_found) == ['test_1', 'test_2', 'test_3', 'test_4'] and _report['unfinished'] == {}
        assert _found['test_2']['status'] == 'ERROR' and '运行它的 worker 进程没了' in _found['test_2']['reason']
        assert all(_found[_n]['status'] == 'PASS' for _n in ('test_1', 'test_3', 'test_4'))

    def test_while_collecting(self, suite):
        _code, _out, _report = suite('"WHOLE"\nimport ctypes\nctypes.CDLL(None)._exit(0)\n')
        assert _code == 1 and _report['collect_error'].startswith('还没有收集完用例，进程以退出码 0 提前结束') and _report['cases'] == []

    def test_after_the_verdict(self, suite):
        """os._exit(0) in an atexit hook: a failed run was a success."""
        _code, _out, _report = suite('import atexit\natexit.register(os._exit, 0)\n\n\ndef test_2():\n    assert that(1) == 2\n')
        assert _code == 1 and _report['unfinished'] == {} and '没有做完' not in _out
        assert suite('import atexit\natexit.register(os._exit, 0)\n')[0] == 0

    def test_a_run_that_ends_well(self, suite):
        _code, _out, _report = suite('def test_2():\n    _p = os.fork()\n    if _p == 0:\n        os._exit(0)\n    os.waitpid(_p, 0)\n'
                                     '    assert that(1) == 1\n')
        assert _code == 0 and _report['unfinished'] == {} and _report['totals']['passed'] == 4 and '没有跑完' not in _out

    def test_a_process_that_forks_and_unwinds_is_not_the_run(self, suite):
        """A child that leaves the case by an exception goes on as a second pytest: it wrote "done" for the first."""
        _code, _out, _report = suite('def test_2():\n    if os.fork() == 0:\n        sys.exit(0)\n    time.sleep(3)\n'
                                     '    ctypes.CDLL(None)._exit(0)\n')
        assert _code == 1 and '没有跑完：进程以退出码 0' in _out

    def test_the_gates_and_the_files_a_pipeline_reads(self, suite):
        (suite.path / 'conf').mkdir()
        _code, _out, _ = suite('def test_2():\n    ctypes.CDLL(None)._exit(0)\n', '--update-baseline', '--junit-xml', 'out.xml')
        assert _code == 1 and '判定基线没有更新：这次运行没有跑完' in _out and not (suite.path / 'conf' / 'judgements.json').exists()
        _root = ET.parse(str(suite.path / 'out.xml')).getroot()
        assert (_root.get('tests'), _root.get('errors')) == ('3', '2')
        assert '没有运行：tests/test_a.py::test_3' in _root.find(".//testcase[@name='unfinished']/error").text

    def test_it_is_kept_for_explain_failure_unless_told_not_to(self, suite):
        suite('def test_2():\n    ctypes.CDLL(None)._exit(0)\n')
        _saved, = (suite.path / 'runs').glob('*.json')
        assert json.loads(_saved.read_text())['unfinished']['not_run'] == 2
        suite('def test_2():\n    ctypes.CDLL(None)._exit(0)\n', '--no-store')
        assert len(list((suite.path / 'runs').glob('*.json'))) == 1

    @pytest.mark.parametrize('number, why', [(signal.SIGTERM, '进程被 SIGTERM 结束'), (signal.SIGINT, 'KeyboardInterrupt')])
    def test_told_to_stop(self, suite, number, why):
        _p = suite.start('def test_2():\n    open("here", "w").close()\n    time.sleep(60)\n')
        self._until(lambda: (suite.path / 'here').exists())
        _p.send_signal(number)
        _out = _p.communicate(timeout=30)[0]
        assert _p.returncode == 1 and '没有跑完：' + why in _out and '还有 2 条用例没有运行' in _out

    def test_killed_itself_it_takes_the_cases_along(self, suite):
        """subprocess.run(timeout=) kills what it started, and waited for ever on the output of what that had started."""
        _p = suite.start('def test_2():\n    open("here", "w").write(str(os.getpid()))\n    time.sleep(60)\n')
        self._until(lambda: (suite.path / 'here').exists() and (suite.path / 'here').read_text())
        _p.kill()
        _p.communicate(timeout=15)
        with pytest.raises(OSError):
            for _ in range(100):
                os.kill(int((suite.path / 'here').read_text()), 0)
                time.sleep(0.05)

    @staticmethod
    def _until(there):
        _end = time.monotonic() + 60
        while not there():
            assert time.monotonic() < _end
            time.sleep(0.05)

    def test_what_was_excluded_is_still_named(self, suite):
        """CR97: --exclude-flaky names what it left out, and a run that ended early had forgotten."""
        _code, _out, _ = suite('def test_2():\n    ctypes.CDLL(None)._exit(0)\n\n\n@pytest.mark.flaky(reason="slow net")\ndef test_f():\n'
                               '    pass\n', '--exclude-flaky')
        assert _code == 1 and '1 条标记为不稳定、被 --exclude-flaky 排除，未进入本次判定：test_f' in _out and '还有 2 条用例没有运行' in _out

    @pytest.mark.parametrize('what', ['tempfile.mkstemp', 'os.fork'])
    def test_with_nowhere_to_write_or_no_process_to_be_had(self, suite, what):
        """CR97: with no temporary directory that can be written, no case was run."""
        (suite.path / 'tests' / 'test_a.py').write_text(HEAD)
        _code = ('import os, sys, tempfile\ndef _no(*a, **k):\n    raise OSError(28, "No space left on device")\n{} = _no\n'
                 'from ipandora.run import command_line\nsys.argv = ["ipandora", "run", "tests"]\ncommand_line()\n').format(what)
        _env = dict(os.environ, HOME=str(suite.path / 'home'))
        _env.pop(watch.OFF_VAR, None)
        _done = subprocess.run([sys.executable, '-c', _code], cwd=str(suite.path), env=_env, capture_output=True, text=True, timeout=120)
        assert _done.returncode == 0 and '可以放行：1 条用例全部通过' in _done.stdout and 'WARN  运行没有看护' in _done.stderr

    def test_not_watched_when_told_not_to(self, suite):
        _code, _out, _report = suite('def test_2():\n    ctypes.CDLL(None)._exit(0)\n', **{watch.OFF_VAR: '1'})
        assert _code == 0 and _report is None                # as it was: what the variable is for says so in the guide
        _code, _, _report = suite('def test_2():\n    os._exit(0)\n', **{watch.OFF_VAR: '1'})
        assert _code == 1 and _report['totals']['total'] == 4

    def test_an_evaluation_is_no_success_either(self, suite):
        (suite.path / 'spec.py').write_text(textwrap.dedent('''\
            import ctypes
            from ipandora.core.assertion import that
            from ipandora.core.eval import dataset

            DATASET = dataset.Dataset(name='d', version='1', tasks=[dataset.Task(id='a', input='x', expected='x')])


            def agent(task):
                ctypes.CDLL(None)._exit(0)


            def grade(task, result):
                return [that(result.output, 'answer') == task.expected]
        '''))
        _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', 'run', 'spec.py'], cwd=str(suite.path), timeout=120,
                               env=dict(os.environ, HOME=str(suite.path)), capture_output=True, text=True)
        assert _done.returncode == 1 and '没有做完就结束了。进程以退出码 0 提前结束' in _done.stderr


class TestAsALibrary:
    """run() in a process of the caller's: the MCP server, a script. Nothing watches it."""

    @pytest.fixture
    def cases(self, tmp_path):
        def _run(body, **kw):
            (tmp_path / 'test_a.py').write_text(HEAD + textwrap.dedent(body) + TAIL)
            return run(str(tmp_path), quiet=True, persist=False, baseline='', **kw)
        return _run

    def test_os_exit_is_the_cases_failure(self, cases):
        _was = os._exit
        _r = cases('def test_2():\n    try:\n        os._exit(0)\n    except Exception:\n        pass\n')
        assert [_c.outcome for _c in _r.cases] == ['passed', 'failed', 'passed', 'passed'] and not _r.ok and _r.unfinished == {}
        assert _r.cases[1].message.startswith('Failed: os._exit(0) 被调用：它会直接结束整个运行') and os._exit is _was
        _f = classify('t', 'failed', _r.cases[1].message)
        assert (_f.category, _f.confidence) == (Category.HARNESS, Confidence.MEDIUM) and '放到子进程里测' in _f.reason

    @pytest.mark.parametrize('body, why, not_run', [
        ('def test_2():\n    pytest.exit("enough", returncode=0)\n', 'enough', 2), ('def test_2():\n    raise KeyboardInterrupt\n', 'KeyboardInterrupt', 2),
        ('def test_2(request):\n    request.session.shouldstop = "out of time"\n    assert that(1) == 1\n', 'out of time', 2)])
    def test_stopped_from_inside(self, cases, body, why, not_run):
        """"No conclusion, an error while collecting", it said, with cases that had passed."""
        _r = cases(body)
        assert _r.unfinished == {'why': why, 'not_run': not_run, 'cases': [_n.replace('test_1', 'test_' + _i) for _n in [_r.cases[0].nodeid]
                                                                          for _i in '34'], 'running': []}
        assert not _r.ok and _r.collect_error == '' and _r.headline().endswith('stopped before the end, 2 did not run')
        _s = _r.summary()
        assert (_s['ok'], _s['unfinished'], _s['not_run']) == (False, why, not_run) and 'neither passed nor failed' in _s['unfinished_hint']

    @pytest.mark.parametrize('stop', ['pytest.exit("enough")', 'raise KeyboardInterrupt'])
    def test_the_case_it_was_stopped_in_is_closed(self, cases, stop, monkeypatch):
        """It stayed open in an MCP server: the next run waited for its account, and wrote into its evidence."""
        from ipandora.core.evidence import recorder
        from ipandora.core.runner import plugin
        monkeypatch.setenv(plugin.RESOURCE_TIMEOUT_VAR, '1')
        _before = recorder.level(), recorder.current()
        _body = '''
            @pytest.fixture
            def account():
                yield
                from ipandora.core.evidence import recorder
                assert recorder.current().nodeid.endswith('test_2')


            @pytest.mark.resource('account:a')
            def test_2(account):
                {}
        '''
        assert cases(_body.format(stop)).unfinished['not_run'] == 2
        assert (recorder.level(), recorder.current()) == _before
        assert cases(_body.format('assert that(1) == 1')).ok

    def test_stopped_at_the_first_failure(self, cases):
        _r = cases('def test_2():\n    assert that(1) == 2\n', extra_args=['-x'])
        assert _r.unfinished['why'] == 'stopping after 1 failures' and _r.unfinished['not_run'] == 2 and len(_r.failures) == 1

    def test_only_collected(self, cases):
        assert cases('', extra_args=['--collect-only']).unfinished == {}

    def test_a_selection_is_the_whole_of_what_was_to_run(self, cases):
        assert cases('', extra_args=['-k', 'test_1']).unfinished == {} and cases('', exclude_flaky=True).unfinished == {}

    def test_in_parallel(self, cases):
        pytest.importorskip('xdist')
        assert cases('', workers=2).unfinished == {} and cases('', workers=2).ok
        _r = cases('def test_2():\n    pytest.exit("enough", returncode=0)\n', workers=2)
        assert not _r.ok and (_r.unfinished or _r.collect_error)
        _r = cases('@pytest.mark.xdist_group("g")\ndef test_2():\n    pass\n', workers=2, extra_args=['--dist=loadgroup'])
        assert _r.unfinished == {} and _r.ok

    def test_a_run_inside_a_case_does_not_write_the_outer_ones_journal(self, cases):
        _j = journal.Journal()
        journal.offer(_j)
        cases('')
        assert journal.take() is None
        _before = _j.read()
        cases('')
        assert _j.read() == _before
        _what = [_e['what'] for _e in _before]
        assert _what == ['run', 'collected', 'began', 'case', 'began', 'case', 'began', 'case', 'ran']


class TestTheJournal:

    def test_what_is_written_is_read(self):
        _j = journal.Journal()
        _j.write('a', x='é\ud800', y=object)
        _j.write('b', n=1)
        assert [_e['what'] for _e in _j.read()] == ['a', 'b'] and _j.read()[1]['n'] == 1
        _j._file.write('[1]\n{"what": "half')
        assert len(_j.read()) == 2
        _j.close()
        assert _j.read() == []

    def test_what_is_not_flushed_goes_with_the_next(self):
        _j = journal.Journal()
        _j.write('a', flush=False)
        assert os.fstat(_j._file.fileno()).st_size == 0
        _j.write('b')
        assert os.pread(_j._file.fileno(), 999, 0) == b'{"what": "a"}\n{"what": "b"}\n'

    def test_it_has_no_name(self, tmp_path, monkeypatch):
        """CR97: killed together with the command, it was left in /tmp with the credentials of every request."""
        monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
        _j = journal.Journal()
        _j.write('a')
        assert list(tmp_path.iterdir()) == [] and len(_j.read()) == 1

    def test_a_disk_that_is_full_does_not_stop_the_run(self):
        _j = journal.Journal()

        def _full(text):
            raise OSError(28, 'No space left on device')
        _j._file = SimpleNamespace(write=_full)
        _j.write('a')
        assert _j.broken.startswith('OSError: [Errno 28]')
        _j.write('b')

    @posix
    def test_a_copy_in_a_child_writes_nothing_until_it_is_its_own(self):
        _j = journal.Journal()
        _j.write('a')
        _pid = os.fork()
        if _pid == 0:
            _j.write('b')
            _j.mine().write('c')
            os.kill(os.getpid(), signal.SIGKILL)
        os.waitpid(_pid, 0)
        assert [_e['what'] for _e in _j.read()] == ['a', 'c']


def _entries(*more, **run_):
    return [dict({'what': 'run', 'run_id': 'run-1', 'selector': 'tests', 'env': 'dev', 'started': time.time() - 5}, **run_),
            {'what': 'collected', 'cases': ['a', 'b', 'c', 'd']}] + list(more)


def _case(nodeid, outcome='passed'):
    return {'what': 'case', 'case': dict(vars(CaseResult(nodeid, outcome)))}


def _began(nodeid):
    return {'what': 'began', 'nodeid': nodeid}


class TestRebuilding:

    def test_serially_the_case_it_was_running_failed(self):
        _r = progress.rebuild(_entries(_began('b'), _case('b', 'failed'), _began('a'), _case('a'), _began('c')), 'WHY')
        assert [(_c.nodeid, _c.outcome, _c.message) for _c in _r.cases] == [
            ('a', 'passed', ''), ('b', 'failed', ''), ('c', 'error', '这条用例运行的时候，WHY')]
        assert _r.unfinished == {'why': 'WHY', 'not_run': 1, 'cases': ['d'], 'running': []} and _r.exit_code == 1
        assert (_r.run_id, _r.selector, _r.env, _r.collect_error) == ('run-1', 'tests', 'dev', '') and 4 < _r.duration < 60

    def test_in_parallel_nobody_knows_which(self):
        _r = progress.rebuild(_entries(_began('a'), _began('b'), _case('a'), _began('c'), workers=True), 'WHY')
        assert [_c.nodeid for _c in _r.cases] == ['a']
        assert _r.unfinished == {'why': 'WHY', 'not_run': 3, 'cases': ['b', 'c', 'd'], 'running': ['b', 'c']}
        _r = progress.rebuild(_entries(_began('a'), workers=True), 'WHY')
        assert _r.cases == [] and _r.unfinished['running'] == ['a']

    def test_after_the_last_case(self):
        _all = [_x for _n in 'abcd' for _x in (_began(_n), _case(_n))]
        _r = progress.rebuild(_entries(*_all), 'WHY')
        assert _r.unfinished == {'why': 'WHY', 'not_run': 0, 'cases': [], 'running': []} and not _r.ok
        assert build(_r).verdict['sentence'].startswith('没有跑完；') and build(_r).verdict['status'] == 'fail'

    def test_before_the_first(self):
        _r = progress.rebuild(_entries()[:1], 'WHY')
        assert _r.collect_error == '还没有收集完用例，WHY' and _r.unfinished == {}

    def test_what_was_left_out(self):
        _e = _entries(_began('a'))
        _e[1].update(deselected=['f'], narrowed=True)
        _r = progress.rebuild(_e, 'WHY')
        assert (_r.deselected, _r.narrowed) == (['f'], True)

    def test_the_first_twenty_are_named_and_all_are_counted(self):
        _u = progress.unfinished('w', [str(_i) for _i in range(30)])
        assert _u['not_run'] == 30 and _u['cases'] == [str(_i) for _i in range(20)]

    def test_renamed_reports_are_not_missing_cases(self):
        assert progress.left_out(['a', 'b'], {'a@g': 1, 'b@g': 1}) == [] and progress.left_out(['a', 'b'], {'a': 1}) == ['b']


class TestTheReport:

    LEFT = {'why': 'token=ghp_' + 'a' * 36, 'not_run': 22, 'cases': ['t.py::<b>'], 'running': ['t.py::r']}         # pragma: allowlist secret

    def _report(self, **kw):
        return build(RunResult(**dict(dict(run_id='run-1', cases=[CaseResult('t.py::a', 'passed', checks=[{'ok': True, 'kind': 'assert'}])],
                                           unfinished=self.LEFT), **kw)))

    def test_it_is_not_releasable_and_says_what_is_missing(self):
        _r = self._report()
        _v = _r.verdict
        assert (_v['status'], _v['releasable'], _v['sentence']) == ('fail', False, '没有跑完，还有 22 条用例没有运行。') and not _r.ok
        assert _v['reasons'] == [{'kind': 'unfinished', 'count': 22}]
        _html = to_html(_r)
        assert '没有运行：t.py::&lt;b&gt;' in _html and '当时正在运行：t.py::r' in _html and '没有运行的共 22 条' in _html
        assert 'ghp_aaaa' not in _html and 'ghp_aaaa' not in json.dumps(_r.to_dict())
        assert build_from_dict(json.loads(json.dumps(_r.to_dict()))).unfinished == _r.unfinished

    def test_nothing_had_run(self):
        assert self._report(cases=[]).verdict['sentence'].startswith('没有跑完，还有 22 条用例没有运行')

    def test_junit(self):
        _root = ET.fromstring(to_junit(self._report()))
        assert (_root.get('tests'), _root.get('errors'), _root.get('failures')) == ('2', '1', '0')
        _error = _root.find("testsuite[@name='ipandora.run']/testcase/error")
        assert _error.get('type') == 'unfinished' and _error.get('message').startswith('没有跑完，还有 22 条用例没有运行：')

    def test_a_shard_that_did_not_finish_is_a_whole_that_did_not(self):
        _whole = self._report(run_id='run-2', unfinished={}, cases=[CaseResult('t.py::z', 'passed', checks=[{'ok': True, 'kind': 'assert'}])])
        _m = merge([self._report().to_dict(), _whole.to_dict()])
        assert not _m.ok and _m.unfinished['not_run'] == 22 and _m.unfinished['why'].startswith('[run-1] ')
        assert _m.unfinished['cases'] == ['t.py::<b>'] and _m.unfinished['running'] == ['t.py::r'] and _m.verdict['status'] == 'fail'
        assert merge([_whole.to_dict()]).unfinished == {}

    def test_every_shard_that_did_not_finish_is_named(self):
        def _shard(run_id, **left):
            _d = self._report(cases=[CaseResult('t.py::' + run_id, 'passed', checks=[{'ok': True, 'kind': 'assert'}])], unfinished={}).to_dict()
            return dict(_d, run_id=run_id, unfinished=left)
        _m = merge([_shard('run-1', why='killed', not_run=15, cases=['a'] * 15, running=['x']), _shard('', why='stopped', cases=['b'] * 15),
                    _shard('', not_run=2, running=['y']), _shard('run-4')], sources=['s1', 's2', '', 's4'])
        assert _m.unfinished == {'why': '[run-1] killed\n[s2] stopped\n[?] ', 'not_run': 17, 'cases': ['a'] * 15 + ['b'] * 5,
                                 'running': ['x', 'y']}

    def test_the_baseline(self):
        """The cases that did not run read as deleted, and a run stopped halfway could be made the baseline."""
        _base = {'version': 1, 'selector': '', 'cases': {'t.py::gone': {'state': 'passed', 'claims': ['x']}}}
        _r = RunResult('run-1', cases=[CaseResult('t.py::a', 'passed')], unfinished=self.LEFT)
        assert [_f for _f in inventory.compare(_base, _r) if _f.nodeid == 't.py::gone'] == []
        with pytest.raises(inventory.NotAcceptable, match='^这次运行没有跑完'):
            inventory.updated(_base, _r)

    def test_kept_and_read_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path))
        store.save(RunResult('run-1', unfinished=self.LEFT))
        assert store.load('run-1').unfinished == self.LEFT


class TestWhoseFaultItIs:

    @pytest.mark.parametrize('ended, category, confidence, says', [
        (0, Category.HARNESS, Confidence.MEDIUM, '退出码 0'), (-9, Category.ENVIRONMENT, Confidence.MEDIUM, '内存不足'),
        (-15, Category.ENVIRONMENT, Confidence.MEDIUM, 'SIGTERM'), (-11, Category.UNKNOWN, Confidence.LOW, 'C 代码')])
    def test_by_how_the_process_ended(self, ended, category, confidence, says):
        _f = classify('t', 'error', '这条用例运行的时候，' + watch.how(ended))
        assert (_f.category, _f.confidence) == (category, confidence) and says in _f.reason

    def test_what_only_mentions_it(self):
        assert 'worker 进程没了' not in classify('t', 'failed', "AssertionError: 'worker gw0 crashed while running' in log").reason
        assert 'worker 进程没了' in classify('t', 'failed', "worker 'gw0' crashed while running 't.py::a'").reason


class TestWatching:

    @pytest.mark.parametrize('ended, says', [
        (3, '进程以退出码 3 提前结束：'), (-9, '进程被 SIGKILL 结束：常见的原因是内存不足'), (-11, '进程被 SIGSEGV 结束：段错误'),
        (-10, '进程被 SIGUSR1 结束'), (-250, '进程被 signal 250 结束')])
    def test_how_it_ended(self, ended, says):
        assert watch.how(ended).startswith(says)

    @pytest.mark.parametrize('argv, command', [(['ipandora'], ''), (['ipandora', '-v', 'run', 'x'], 'run'), (['ipandora', '-V'], '')])
    def test_which_command(self, argv, command):
        assert watch.command_of(argv) == command

    def test_when(self, monkeypatch):
        for _m in watch.FOLLOWERS:
            monkeypatch.delitem(sys.modules, _m, raising=False)
        monkeypatch.delenv(watch.OFF_VAR, raising=False)
        monkeypatch.setattr(sys, 'gettrace', lambda: None)
        _run = ['ipandora', 'run', 'x']
        assert watch.watchable(_run) is hasattr(os, 'fork')
        assert not watch.watchable(['ipandora', 'mcp']) and not watch.watchable(['ipandora', 'merge', 'a'])
        for _m in watch.FOLLOWERS:
            with monkeypatch.context() as _c:
                _c.setitem(sys.modules, _m, SimpleNamespace())
                assert not watch.watchable(_run)
        monkeypatch.setenv(watch.OFF_VAR, '1')
        assert not watch.watchable(_run)

    @pytest.mark.parametrize('value, code', [(None, 0), (0, 0), (2, 2), (True, True), ('a message', 1)])
    def test_the_code_of_an_exit(self, value, code):
        assert watch.exit_code(value) == code

    @posix
    def test_without_prctl(self, monkeypatch):
        """macOS: a thread looks whether the parent is there."""
        import ctypes
        _killed = threading.Event()

        def _no(*args, **kwargs):
            raise OSError('no such symbol')
        monkeypatch.setattr(ctypes, 'CDLL', _no)
        monkeypatch.setattr(watch.os, 'kill', lambda pid, number: _killed.set() if (pid, number) == (os.getpid(), signal.SIGKILL) else None)
        watch._end_with(-1)
        assert _killed.wait(10)


class TestSysExit:
    """sys.exit() outside the cases went past pytest, and past the report: exit 0, and not a word (CR99)."""

    CASES = 'def test_a():\n    assert 1 == 2\n\n\ndef test_b():\n    assert 1 + 1 == 2\n'

    @pytest.mark.parametrize('hook,ran', [('pytest_unconfigure()', True), ('pytest_sessionfinish()', True),
                                          ('pytest_configure()', False), ('pytest_collection()', False)])
    @pytest.mark.parametrize('code', ['0', '', '"bye"'])
    def test_in_a_hook(self, tmp_path, hook, ran, code):
        (tmp_path / 'test_x.py').write_text(self.CASES, encoding='utf-8')
        (tmp_path / 'conftest.py').write_text('import sys\n\n\ndef {}:\n    sys.exit({})\n'.format(hook, code), encoding='utf-8')
        _run = run(str(tmp_path), persist=False, quiet=True, baseline='')
        assert not _run.ok and not build(_run).verdict['releasable']
        assert len(_run.cases) == (2 if ran else 0)
        if hook == 'pytest_unconfigure()':               # the others pytest catches, and says so itself
            assert 'sys.exit({!r})'.format({'0': 0, '': None}.get(code, 'bye')) in _run.unfinished['why']

    def test_as_conftest_is_read(self, tmp_path):
        (tmp_path / 'test_x.py').write_text(self.CASES, encoding='utf-8')
        (tmp_path / 'conftest.py').write_text('import sys\n\nsys.exit(0)\n', encoding='utf-8')
        _run = run(str(tmp_path), persist=False, quiet=True, baseline='')
        assert not _run.ok and not build(_run).verdict['releasable']
