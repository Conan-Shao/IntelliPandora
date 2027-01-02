# -*- coding: utf-8 -*-
"""
@File  : test_cli.py
@Time  : 2026-12-03

A command-line tool as the system under test (core/cli.py, decision 22):
every command in the case's evidence with credentials replaced, a command
that cannot hang the run, the ones that did not start or did not finish told
from the tool's own answers, and stdout judged like an HTTP body.

The tool is a script written for the test, run with this interpreter; the
last class runs public commands -- git and python -- as they are.
"""
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import traceback
import uuid

import pytest

from ipandora.core import cli, faults, tracing
from ipandora.core.assertion import assert_all, field, schema_conforms
from ipandora.core.evidence import Exchange, recorder
from ipandora.core.report.redact import MASK
from ipandora.core.triage.rules import Category, Confidence, classify

POSIX = os.name == 'posix'

TOOL = '''
    import json, os, signal, subprocess, sys, time
    args = sys.argv[1:]
    if args[:2] == ['orders', 'list']:
        print(json.dumps({'orders': [{'id': 'A1', 'total': 100}, {'id': 'A2', 'total': 250}]}))
    elif args[:1] == ['fail']:
        print('reading config', file=sys.stderr)
        print('error: no such order', file=sys.stderr)
        sys.exit(2)
    elif args[:1] == ['echo']:
        sys.stdout.write(sys.stdin.read())
    elif args[:1] == ['env']:
        print(os.environ.get(args[1], '<unset>'))
    elif args[:1] == ['cwd']:
        print(os.getcwd())
    elif args[:1] == ['say']:
        print(' '.join(args[1:]))
        print('said ' + ' '.join(args[1:]), file=sys.stderr)
    elif args[:1] == ['sleep']:
        print('started', flush=True)
        print('working', file=sys.stderr, flush=True)
        time.sleep(float(args[1]))
        print('done')
    elif args[:1] == ['spawn']:
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        open(args[1], 'w').write(str(child.pid))
        print('spawned', flush=True)
        time.sleep(60)
    elif args[:1] == ['late']:
        # a grandchild that keeps the pipes and writes after this process is gone: "late " and a byte that is not text.
        # args[2] only marks it, so that the test can stop its own grandchildren and nobody else's
        subprocess.Popen([sys.executable, '-c', 'import sys, time; time.sleep(float(sys.argv[1])); '
                          'sys.stdout.buffer.write(bytes([108, 97, 116, 101, 32, 255, 10])); sys.stdout.flush(); '
                          'sys.stderr.write("late too" + chr(10)); sys.stderr.flush(); time.sleep(60)'] + args[1:3])
        print('spawned', flush=True)
        print('warned', file=sys.stderr, flush=True)
        time.sleep(60)
    elif args[:1] == ['stdin']:
        print('null' if os.path.samestat(os.fstat(0), os.stat(os.devnull)) else 'not null')
    elif args[:1] == ['ask']:
        answer = input('continue? ')
        print('answered ' + answer)
    elif args[:1] == ['logs']:
        print(json.dumps({'level': 'info', 'msg': 'a'}))
        print()
        print(json.dumps({'level': 'warn', 'msg': 'b'}))
        if args[1:] == ['--broken']:
            print('Traceback (most recent call last):')
    elif args[:1] == ['crash']:
        os.kill(os.getpid(), signal.SIGSEGV)
    elif args[:1] == ['bytes']:
        sys.stdout.buffer.write(b'ok \\xff\\xfe end')
    elif args[:1] == ['noise']:
        sys.stderr.write('x' * int(args[1]))
    elif args[:1] == ['--help']:
        print('usage: shop [--json] [--json-lines] {orders,logs} ...')
        print('  orders      list and show orders')
        print('  --json      print JSON')
    else:
        print('unknown command', file=sys.stderr)
        sys.exit(64)
'''


@pytest.fixture
def shop(tmp_path):
    """The tool under test, as an argument list to add to."""
    _file = tmp_path / 'shop.py'
    _file.write_text(textwrap.dedent(TOOL), encoding='utf-8')
    return [sys.executable, str(_file)]


@pytest.fixture
def case():
    recorder.begin('test_cli::case')
    yield recorder.current()
    recorder.end('test_cli::case')


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    monkeypatch.setattr(tracing, '_settings', lambda: {})
    monkeypatch.delenv(cli.TRACEPARENT, raising=False)


def raised(exc) -> str:
    """The failure as pytest's report gives it to triage."""
    return 'E   ' + ''.join(traceback.format_exception_only(type(exc), exc)).strip()


def failure(*checks) -> str:
    with pytest.raises(AssertionError) as _e:
        assert_all(*checks)
    return str(_e.value)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # a zombie still answers signal 0: it is gone once its state says so
    try:
        with open('/proc/{}/stat'.format(pid)) as _f:
            return _f.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except OSError:
        return True


class TestRun:

    def test_it_is_subprocess_run_with_the_output_captured_as_text(self, shop):
        _r = cli.run(shop + ['orders', 'list'])
        assert isinstance(_r, subprocess.CompletedProcess) and isinstance(_r, cli.Result)
        assert _r.returncode == 0 and _r.ok and _r.stderr == '' and _r.args == shop + ['orders', 'list']
        assert _r.stdout.startswith('{"orders"') and _r.text == _r.stdout
        assert _r.json()['orders'][0]['id'] == 'A1'
        assert 0 < _r.ms < 30000

    def test_stdout_is_judged_like_an_http_body(self, shop):
        _r = cli.run(shop + ['orders', 'list'])
        _schema = {'type': 'object', 'required': ['orders'],
                   'properties': {'orders': {'type': 'array', 'items': {'required': ['id', 'total']}}}}
        _checks = assert_all(cli.exit_ok(_r), field(_r, 'orders.0.id') == 'A1', field(_r, 'orders').len() == 2,
                             field(_r, 'orders').each('total') > 0, schema_conforms(_r, _schema))
        assert [_c.claim for _c in _checks][:2] == ['exit code == 0', "orders.0.id == 'A1'"]

    def test_output_that_is_not_json_is_a_failed_judgement(self, shop):
        _r = cli.run(shop + ['say', 'hello'])
        _check = field(_r, 'orders') == 1
        assert not _check.ok and 'not JSON' in _check.expr

    def test_a_non_zero_exit_code_is_an_answer_not_an_exception(self, shop):
        _r = cli.run(shop + ['fail'])
        assert _r.returncode == 2 and not _r.ok and 'no such order' in _r.stderr
        assert cli.exit_is(_r, 2).ok and cli.exit_is(_r, 2).claim == 'exit code == 2'
        _check = cli.exit_ok(_r)
        assert not _check.ok and _check.src == 'api' and _check.claim == 'exit code == 0'
        # the reason the tool gave is in the judgement, on one line
        assert _check.expr == 'exit code = 2 (expected 0); stderr: 「reading config | error: no such order」'

    def test_a_passed_exit_judgement_does_not_quote_stderr(self, shop):
        assert cli.exit_ok(cli.run(shop + ['say', 'x'])).expr == 'exit code = 0 (expected 0)'

    def test_only_an_exit_code_is_judged(self):
        _check = cli.exit_ok(object())
        assert not _check.ok and 'not the result of a command' in _check.expr
        assert not cli.exit_is(cli.Result(['x'], True), 1).ok           # True is not exit code 1

    def test_check_raises_what_subprocess_raises(self, shop):
        with pytest.raises(subprocess.CalledProcessError) as _e:
            cli.run(shop + ['fail'], check=True)
        _err = _e.value
        assert isinstance(_err, cli.CommandFailedError) and _err.returncode == 2
        assert 'no such order' in _err.stderr and _err.result.returncode == 2
        assert str(_err).startswith('命令以 exit 2 结束：') and 'stderr: 「reading config | error: no such order」' in str(_err)
        assert cli.run(shop + ['say', 'x'], check=True).returncode == 0

    def test_input_goes_to_stdin(self, shop):
        assert cli.run(shop + ['echo'], input='one\ntwo\n').stdout == 'one\ntwo\n'

    def test_without_input_stdin_is_closed_so_a_question_does_not_hang(self, shop):
        _started = time.monotonic()
        _r = cli.run(shop + ['ask'], timeout=20)
        assert _r.returncode == 1 and 'EOFError' in _r.stderr
        assert time.monotonic() - _started < 15
        assert cli.run(shop + ['ask'], input='yes\n').stdout == 'continue? answered yes\n'

    def test_bytes_when_asked(self, shop):
        _r = cli.run(shop + ['orders', 'list'], text=False)
        assert isinstance(_r.stdout, bytes) and (field(_r, 'orders.1.id') == 'A2').ok
        assert cli.run(shop + ['echo'], input=b'raw', text=False).stdout == b'raw'

    def test_bytes_that_are_not_text_are_replaced_not_raised(self, shop):
        assert cli.run(shop + ['bytes']).stdout == 'ok �� end'
        assert cli.run(shop + ['bytes'], text=False).stdout == b'ok \xff\xfe end'

    def test_env_and_cwd_reach_the_command(self, shop, tmp_path):
        assert cli.run(shop + ['env', 'SHOP_REGION'], env=dict(os.environ, SHOP_REGION='eu')).stdout == 'eu\n'
        assert cli.run(shop + ['env', 'SHOP_REGION']).stdout == '<unset>\n'
        assert os.path.realpath(cli.run(shop + ['cwd'], cwd=tmp_path).stdout.strip()) == os.path.realpath(tmp_path)

    def test_a_shell_command_when_asked(self, shop, case):
        _r = cli.run('echo one && echo two', shell=True)
        assert _r.stdout == 'one\ntwo\n' and case.exchanges[0]['url'] == 'echo one && echo two'

    def test_what_is_not_captured_is_not_there(self, shop, case):
        _r = cli.run(shop + ['say', 'x'], capture_output=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert _r.stdout is None and _r.stderr is None
        assert not (cli.stdout(_r) == '').ok and 'not captured' in (cli.stdout(_r) == '').expr
        assert not (cli.lines(_r).len() == 0).ok and not (cli.json_lines(_r).len() == 0).ok

    @pytest.mark.skipif(not POSIX, reason='signals')
    def test_a_command_a_signal_ended(self, shop):
        _r = cli.run(shop + ['crash'])
        assert _r.returncode == -signal.SIGSEGV and cli.outcome(_r.returncode) == 'signal SIGSEGV'
        assert cli.exit_ok(_r).expr.startswith('exit code = signal SIGSEGV (expected 0)')

    def test_outcomes(self):
        assert [cli.outcome(_c) for _c in (0, 2, -9, -250)] == ['exit 0', 'exit 2', 'signal SIGKILL', 'signal 250']


class TestTimeout:

    def test_at_the_limit_the_command_is_killed_and_what_it_wrote_is_kept(self, shop, case):
        _started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired) as _e:
            cli.run(shop + ['sleep', '30'], timeout=1)
        assert time.monotonic() - _started < 10
        _err = _e.value
        assert isinstance(_err, cli.CommandTimeoutError) and _err.timeout == 1
        assert _err.output == 'started\n' and _err.stderr == 'working\n'
        assert _err.result.stdout == 'started\n' and _err.result.returncode != 0
        assert str(_err).startswith('命令在 1 秒内没有结束，已终止：') and str(_err).endswith('stderr: 「working」')
        [_ex] = case.exchanges
        assert _ex['reason'] == 'timeout' and _ex['error'] == str(_err)
        assert _ex['response_body'] == 'started\n' and _ex['stderr'] == 'working\n' and _ex['ms'] >= 1000
        assert _ex['request_headers']['timeout'] == '1s'

    def test_a_timeout_is_the_environment_with_less_confidence(self, shop):
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run(shop + ['sleep', '30'], timeout=0.5)
        _finding = classify('t::c', 'failed', raised(_e.value))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.MEDIUM), _finding
        assert '命令在时限内没有结束' in _finding.reason and '那是缺陷' in _finding.reason

    @pytest.mark.skipif(not POSIX, reason='process groups')
    def test_what_the_command_started_is_killed_with_it(self, shop, tmp_path):
        _pidfile = tmp_path / 'child.pid'
        _started = time.monotonic()
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run(shop + ['spawn', str(_pidfile)], timeout=2)
        # the grandchild held the pipes: without the group kill this waited KILL_GRACE and left it running
        assert time.monotonic() - _started < 2 + cli.KILL_GRACE
        assert _e.value.output == 'spawned\n'
        _pid = int(_pidfile.read_text())
        _deadline = time.monotonic() + 5
        while alive(_pid) and time.monotonic() < _deadline:
            time.sleep(0.05)
        assert not alive(_pid)

    @pytest.mark.skipif(not POSIX, reason='process groups')
    def test_a_session_the_test_did_not_want(self, shop, tmp_path, monkeypatch):
        monkeypatch.setattr(cli, 'KILL_GRACE', 0.5)
        _pidfile = tmp_path / 'child.pid'
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run(shop + ['spawn', str(_pidfile)], timeout=2, start_new_session=False)
        # only the command is killed; what it had written is still read, without waiting for the grandchild
        assert _e.value.output == 'spawned\n'
        _pid = int(_pidfile.read_text())
        assert alive(_pid)
        os.kill(_pid, signal.SIGKILL)

    def test_no_limit_when_asked(self, shop, case):
        assert cli.run(shop + ['say', 'x'], timeout=None).returncode == 0
        assert 'timeout' not in case.exchanges[0]['request_headers']

    def test_the_default_limit(self, shop, case):
        cli.run(shop + ['say', 'x'])
        assert cli.DEFAULT_TIMEOUT == 60 and case.exchanges[0]['request_headers']['timeout'] == '60s'


class TestNotStarted:

    def test_a_command_that_is_not_there(self, case):
        with pytest.raises(FileNotFoundError) as _e:
            cli.run(['no-such-tool-ipandora', '--version'])
        _err = _e.value
        assert isinstance(_err, cli.CommandNotFoundError) and _err.errno and _err.filename
        assert str(_err) == "命令没有启动：找不到可执行文件 'no-such-tool-ipandora'（不在 PATH 里，或路径不对）"
        [_ex] = case.exchanges
        assert _ex['reason'] == 'not started' and _ex['error'] == str(_err) and _ex['url'] == 'no-such-tool-ipandora --version'
        _finding = classify('t::c', 'failed', raised(_err))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.HIGH), _finding
        assert '命令没有启动' in _finding.reason

    @pytest.mark.skipif(not POSIX, reason='permission bits')
    def test_a_file_that_may_not_be_executed(self, tmp_path, case):
        _file = tmp_path / 'tool'
        _file.write_text('#!/bin/sh\necho hi\n')
        _file.chmod(0o644)
        with pytest.raises(PermissionError) as _e:
            cli.run([str(_file)])
        assert isinstance(_e.value, cli.CommandNotExecutableError) and '没有执行权限' in str(_e.value)
        assert case.exchanges[0]['reason'] == 'not started'
        assert classify('t::c', 'failed', raised(_e.value)).category == Category.ENVIRONMENT

    def test_a_directory_that_is_not_there_is_the_tests_own_mistake(self, shop, tmp_path, case):
        with pytest.raises(FileNotFoundError) as _e:
            cli.run(shop + ['cwd'], cwd=tmp_path / 'nowhere')
        assert not isinstance(_e.value, cli.CommandNotFoundError)
        assert case.exchanges[0]['reason'] == 'not started' and 'nowhere' in case.exchanges[0]['error']
        assert classify('t::c', 'failed', raised(_e.value)).category != Category.ENVIRONMENT

    def test_the_fault_the_case_injected_is_named(self, shop, case, monkeypatch, tmp_path):
        class _Nothing(faults.Backend):
            name = 'nothing'

            def where(self):
                return 'in-process'

            def apply(self, fault):
                pass

            def undo(self, fault):
                pass

            def clean(self):
                return []
        monkeypatch.setattr(faults, '_BACKENDS', dict(faults._BACKENDS))
        faults.register('nothing', _Nothing)
        monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': ['nothing']})
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        with faults.injected(faults.Fault('orders-db', 'down', {}, backend='nothing')):
            with pytest.raises(cli.CommandTimeoutError) as _e:
                cli.run(shop + ['sleep', '30'], timeout=0.5)
        assert str(_e.value).endswith('({}: down(orders-db))'.format(faults.INJECTED_MARKER))
        _finding = classify('t::c', 'failed', raised(_e.value), faults=case.faults)
        assert _finding.category == Category.INJECTED and '命令没有按时结束' in _finding.reason, _finding
        with pytest.raises(cli.CommandTimeoutError) as _e:           # after the fault was undone: the environment
            cli.run(shop + ['sleep', '30'], timeout=0.5)
        assert classify('t::c', 'failed', raised(_e.value)).category == Category.ENVIRONMENT


class TestTriage:

    def test_an_exit_code_the_test_did_not_expect_is_a_defect(self, shop):
        _finding = classify('t::c', 'failed', failure(cli.exit_ok(cli.run(shop + ['fail']))))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.HIGH), _finding

    def test_stderr_quoting_a_timeout_does_not_make_it_the_environment(self, shop):
        _r = cli.run(shop + ['say', 'upstream timed out, could not connect'])
        _r.returncode = 1
        _finding = classify('t::c', 'failed', failure(cli.exit_ok(_r)))
        assert _finding.category == Category.DEFECT, _finding

    def test_an_option_taken_away_is_a_contract_change(self, shop):
        _help = cli.run(shop + ['--help'])
        _finding = classify('t::c', 'failed', failure(cli.offers(_help, '--json', '--yaml')))
        assert (_finding.category, _finding.confidence) == (Category.CONTRACT, Confidence.HIGH), _finding

    def test_output_of_another_shape_is_a_contract_change(self, shop):
        _r = cli.run(shop + ['orders', 'list'])
        _finding = classify('t::c', 'failed', failure(schema_conforms(_r, {'required': ['orders', 'next_page']})))
        assert _finding.category == Category.CONTRACT, _finding

    def test_check_true_failing_is_the_tools_answer(self, shop):
        with pytest.raises(cli.CommandFailedError) as _e:
            cli.run(shop + ['fail'], check=True)
        _finding = classify('t::c', 'failed', raised(_e.value))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.MEDIUM), _finding
        assert '非零退出码' in _finding.reason
        # in a fixture it is the setup that broke
        assert classify('t::c', 'error', raised(_e.value)).category == Category.HARNESS

    def test_a_whole_run(self, shop, tmp_path):
        from ipandora.core.runner import run
        from ipandora.core.triage import triage
        _suite = tmp_path / 'suite'
        _suite.mkdir()
        (_suite / 'test_shop.py').write_text(textwrap.dedent('''
            from ipandora.core import cli
            from ipandora.core.assertion import assert_all, field

            SHOP = {shop!r}

            def test_list():
                r = cli.run(SHOP + ['orders', 'list'], mask=['A2'])
                assert_all(cli.exit_ok(r), field(r, 'orders').len() == 2)

            def test_fail():
                assert_all(cli.exit_ok(cli.run(SHOP + ['fail'])))

            def test_missing():
                cli.run(['no-such-tool-ipandora'])
        ''').format(shop=shop), encoding='utf-8')
        _result = run(str(_suite), persist=False, quiet=True, baseline='')
        _cases = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert [_cases[_n].outcome for _n in ('test_list', 'test_fail', 'test_missing')] == ['passed', 'failed', 'failed']
        [_ex] = _cases['test_list'].exchanges
        assert _ex['protocol'] == 'cli' and _ex['reason'] == 'exit 0' and '"A1"' in _ex['response_body']
        assert 'A2' not in _ex['response_body'] and MASK in _ex['response_body']
        assert _cases['test_fail'].exchanges[0]['stderr'].endswith('error: no such order\n')
        _found = {_f.nodeid.split('::')[-1]: _f.category for _f in triage(_result).findings}
        assert _found == {'test_fail': Category.DEFECT, 'test_missing': Category.ENVIRONMENT}


class TestEvidence:

    def test_a_command_is_recorded_next_to_the_requests(self, shop, case):
        cli.run(shop + ['say', 'hello'], input='in\n')
        [_ex] = case.exchanges
        assert _ex['method'] == 'CLI' and _ex['protocol'] == 'cli'
        assert _ex['url'].endswith('shop.py say hello') and _ex['url'].startswith(sys.executable)
        assert (_ex['reason'], _ex['status'], _ex['error']) == ('exit 0', 0, '')
        assert (_ex['request_body'], _ex['response_body'], _ex['stderr']) == ('in\n', 'hello\n', 'said hello\n')
        assert _ex['ms'] > 0 and _ex['request_headers'] == {'cwd': os.getcwd(), 'timeout': '60s'}
        assert Exchange(**_ex).ok

    def test_a_failed_command(self, shop, case):
        cli.run(shop + ['fail'])
        [_ex] = case.exchanges
        assert (_ex['reason'], _ex['status']) == ('exit 2', 2) and 'no such order' in _ex['stderr']
        assert _ex['request_body'] is None and not Exchange(**_ex).ok

    def test_arguments_are_quoted_as_a_shell_would_need(self, shop, case):
        cli.run(shop + ['say', 'two words', "it's"])
        assert case.exchanges[0]['url'].endswith("say 'two words' 'it'\"'\"'s'")

    def test_the_environment_is_recorded_by_name_only(self, shop, case, tmp_path):
        _env = dict(os.environ, SHOP_TOKEN='s3cr3t-value', SHOP_REGION='eu')
        _env.pop('HOME', None)
        cli.run(shop + ['env', 'SHOP_REGION'], env=_env, cwd=tmp_path)
        _where = case.exchanges[0]['request_headers']
        assert _where['env'] == 'SHOP_REGION, SHOP_TOKEN' + ('；去掉 1 个' if 'HOME' in os.environ else '')
        assert _where['cwd'] == str(tmp_path) and 's3cr3t-value' not in str(case.exchanges)
        cli.run(shop + ['say', 'x'], env=dict(os.environ))
        assert 'env' not in case.exchanges[1]['request_headers']

    def test_outside_a_case_nothing_is_recorded_and_nothing_fails(self, shop):
        assert recorder.current() is None
        assert cli.run(shop + ['say', 'x']).returncode == 0

    def test_a_long_stderr_is_cut_in_the_evidence_not_in_the_result(self, shop, case):
        _r = cli.run(shop + ['noise', '300000'])
        assert len(_r.stderr) == 300000
        assert len(case.exchanges[0]['stderr']) < 300000 and 'truncated, 300000 chars' in case.exchanges[0]['stderr']
        assert len(cli.exit_is(_r, 1).expr) < 400

    def test_json_output_is_indented_in_the_evidence(self, shop, case):
        cli.run(shop + ['orders', 'list'])
        assert '\n  "orders": [' in case.exchanges[0]['response_body']


class TestRedaction:
    SECRET = 's3cr3t-Value-91'  # pragma: allowlist secret

    def test_the_value_of_an_option_named_like_a_credential(self, shop, case):
        _r = cli.run(shop + ['say', '--token', self.SECRET, '--api-key=' + self.SECRET, '--region', 'eu'])
        assert self.SECRET in _r.stdout                                 # it reached the tool
        _url = case.exchanges[0]['url']
        assert _url.endswith('say --token {0} --api-key={0} --region eu'.format(MASK))
        assert _r.command == _url and self.SECRET not in ' '.join(_r.shown)

    def test_values_the_test_names_are_replaced_everywhere(self, shop, case):
        _r = cli.run(shop + ['say', 'login', 'alice', self.SECRET], mask=[self.SECRET], input='pw=' + self.SECRET)
        assert self.SECRET in _r.stdout and self.SECRET in _r.stderr    # the test still reads what the tool wrote
        _ex = case.exchanges[0]
        assert self.SECRET not in str(_ex)
        assert _ex['url'].endswith('say login alice ' + MASK)
        assert _ex['response_body'] == 'login alice {}\n'.format(MASK) and MASK in _ex['stderr']
        assert _ex['request_body'] == 'pw=' + MASK

    def test_judgements_read_what_the_evidence_shows(self, shop):
        _r = cli.run(shop + ['echo'], mask=[self.SECRET],
                     input='{{"user": "alice", "session": "{}"}}\n'.format(self.SECRET))
        assert self.SECRET in _r.stdout and self.SECRET in _r.json()['session']        # the test's own code: as written
        _checks = [cli.stdout(_r) == 'x', cli.lines(_r) == [], cli.json_lines(_r).len() == 0, field(_r, 'session') == 'x',
                   cli.stderr(cli.run(shop + ['say', self.SECRET], mask=[self.SECRET])) == '']
        assert not any(_c.ok for _c in _checks) and self.SECRET not in ''.join(_c.expr for _c in _checks)
        assert_all(field(_r, 'session') == MASK, field(_r, 'user') == 'alice', cli.stdout(_r).contains(MASK))
        assert self.SECRET not in failure(*_checks)
        # nothing to replace: what was written, bytes as bytes
        _raw = cli.run(shop + ['echo'], input=b'plain', text=False, mask=[self.SECRET])
        assert cli.seen(_raw, 'stdout') == b'plain' and _raw.text == b'plain'
        assert cli.seen(cli.run(shop + ['echo'], input=self.SECRET.encode(), text=False, mask=[self.SECRET]), 'stdout') == MASK

    def test_a_result_quoted_by_a_plain_assert_shows_no_credential(self, shop):
        _r = cli.run(shop + ['fail', '--token', self.SECRET, 'pw-' + self.SECRET], mask=['pw-' + self.SECRET])
        assert repr(_r).startswith('Result(') and repr(_r).endswith('fail --token {0} {0}: exit 2)'.format(MASK))
        with pytest.raises(cli.CommandFailedError) as _e:
            cli.run(shop + ['fail', '--token', self.SECRET], check=True)
        assert self.SECRET not in repr(_e.value) and self.SECRET not in repr(_e.value.result)

    def test_a_credential_is_not_in_the_errors_either(self, shop, case):
        with pytest.raises(cli.CommandFailedError) as _e:
            cli.run(shop + ['nope', '--password', self.SECRET], check=True)
        assert self.SECRET not in str(_e.value) and '--password ' + MASK in str(_e.value)
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run(shop + ['sleep', '30', self.SECRET], timeout=0.5, mask=self.SECRET)
        assert self.SECRET not in str(_e.value) and MASK in str(_e.value)
        with pytest.raises(cli.CommandNotFoundError) as _e:
            cli.run(['no-such-tool-ipandora', '--token', self.SECRET])
        assert self.SECRET not in str(_e.value) + str(case.exchanges)

    def test_a_failed_judgement_quotes_stderr_without_the_credential(self, shop):
        _r = cli.run(shop + ['say', self.SECRET], mask=[self.SECRET])
        _r.returncode = 3
        assert cli.exit_ok(_r).expr == 'exit code = 3 (expected 0); stderr: 「said ' + MASK + '」'

    def test_what_is_replaced_in_the_arguments(self):
        _shown = cli.shown_args
        assert _shown(['tool', '--token', 'abc', 'x']) == ['tool', '--token', MASK, 'x']
        assert _shown(['tool', '-password', 'abc']) == ['tool', '-password', MASK]
        assert _shown(['tool', '--secret-key=abc']) == ['tool', '--secret-key=' + MASK]
        assert _shown(['tool', '-H', 'Authorization: Bearer abcdefgh12345678']) == ['tool', '-H', 'Authorization: ' + MASK]
        # an option followed by another option has no value to hide; the one after it is judged afresh
        assert _shown(['tool', '--token', '--verbose', 'x']) == ['tool', '--token', '--verbose', 'x']
        # too much rather than too little: the name is all there is to go by
        assert _shown(['tool', '--token-file', '/run/t']) == ['tool', '--token-file', MASK]
        # the program is not an option, whatever it is called
        assert _shown(['token-tool', 'abc']) == ['token-tool', 'abc']
        assert _shown(['tool', '--region', 'eu', '-p', 'abc']) == ['tool', '--region', 'eu', '-p', 'abc']
        assert _shown(['tool', '-p', 'abc'], ['abc']) == ['tool', '-p', MASK]
        assert _shown('tool') == ['tool'] and _shown([b'tool', os.path.join('a', 'b')]) == ['tool', os.path.join('a', 'b')]

    def test_a_value_inside_another_is_replaced_whole(self, shop, case):
        cli.run(shop + ['say', 'abc-123-xyz'], mask=['abc', 'abc-123-xyz', '', None])
        assert case.exchanges[0]['response_body'] == MASK + '\n'

    def test_a_shell_command_is_redacted_as_text(self, case):
        cli.run('echo token=abc123 >/dev/null', shell=True)
        assert case.exchanges[0]['url'] == 'echo token={} >/dev/null'.format(MASK)

    def test_the_report_redacts_what_the_tool_printed(self, shop, case):
        from ipandora.core.report.builder import _redact_exchange
        cli.run(shop + ['echo'], input='{"token": "abc123", "id": 1}')  # pragma: allowlist secret
        _shown = _redact_exchange(case.exchanges[0])
        assert 'abc123' not in str(_shown) and '"id": 1' in _shown['response_body']


class TestJudgements:

    def test_stdout_and_stderr_as_written(self, shop):
        _r = cli.run(shop + ['say', 'created', 'A1'])
        _checks = assert_all(cli.stdout(_r) == 'created A1\n', cli.stdout(_r).contains('created'),
                             cli.stdout(_r).matches(r'^created \w+$'), cli.stderr(_r).startswith('said'))
        assert [_c.claim for _c in _checks][0] == "stdout == 'created A1\\n'" and _checks[0].src == 'api'
        _wrong = cli.stderr(_r) == ''
        assert not _wrong.ok and "stderr = 'said created A1\\n'" in _wrong.expr

    def test_lines(self, shop):
        _r = cli.run(shop + ['echo'], input='v1.2.3\nbuild 7\n')
        assert_all(cli.lines(_r) == ['v1.2.3', 'build 7'], cli.lines(_r).len() == 2, cli.lines(_r).contains('build 7'))
        assert (cli.lines(cli.run(shop + ['echo'], input=b'x', text=False)) == ['x']).ok

    def test_json_lines(self, shop):
        _r = cli.run(shop + ['logs'])
        assert_all(cli.json_lines(_r).len() == 2, cli.json_lines(_r).each('level').is_in(['info', 'warn']))

    def test_a_line_that_is_not_json_is_a_failed_judgement(self, shop):
        _check = cli.json_lines(cli.run(shop + ['logs', '--broken'])).len() == 3
        assert not _check.ok and 'line 4 of stdout is not JSON' in _check.expr and 'Traceback' in _check.expr

    def test_the_help_lists_what_callers_use(self, shop):
        _help = cli.run(shop + ['--help'])
        _checks = assert_all(cli.offers(_help, 'orders', '--json', '--json-lines'))
        assert [(_c.claim, _c.src) for _c in _checks] == [
            ('help lists orders', 'schema'), ('help lists --json', 'schema'), ('help lists --json-lines', 'schema')]

    def test_a_name_is_a_word_of_its_own(self, shop):
        _help = cli.Result(['shop', '--help'], 0, 'usage: shop [--json-lines] {reorders}\n', '', command='shop --help')
        _json, _orders, _lines = cli.offers(_help, '--json', 'orders', '--json-lines')
        assert (_json.ok, _orders.ok, _lines.ok) == (False, False, True)
        assert _json.expr == '--json is not in the help of: shop --help'

    def test_an_option_written_with_its_negation(self):
        _help = cli.Result(['git', 'commit', '-h'], 129, '', '    -a, --[no-]all        commit all changed files\n')
        _all, _no, _other = cli.offers(_help, '--all', '--no-all', '--no-al')
        assert (_all.ok, _no.ok, _other.ok) == (True, True, False)

    def test_help_printed_to_stderr_counts(self):
        _help = cli.Result(['tool'], 2, '', 'usage: tool [--force]\n')
        assert cli.offers(_help, '--force')[0].ok and cli.offers(object(), '--force')[0].ok is False


class TestTracing:

    def test_a_command_of_a_case_is_in_its_trace(self, shop, case, monkeypatch):
        monkeypatch.setattr(tracing, '_settings', lambda: {'enabled': True})
        _seen = [tracing.parse(cli.run(shop + ['env', 'TRACEPARENT']).stdout.strip()) for _ in range(2)]
        assert _seen[0]['trace_id'] == _seen[1]['trace_id'] == case.trace_id
        assert _seen[0]['span_id'] != _seen[1]['span_id']
        assert [_e['trace_id'] for _e in case.exchanges] == [case.trace_id] * 2
        # the rest of the environment is still there, and the variable is not something the test set
        assert cli.run(shop + ['env', 'PATH']).stdout.strip() == os.environ['PATH']
        assert 'env' not in case.exchanges[0]['request_headers']

    def test_a_traceparent_the_test_set_is_kept(self, shop, case, monkeypatch):
        monkeypatch.setattr(tracing, '_settings', lambda: {'enabled': True})
        _own = '00-{}-{}-01'.format('ab' * 16, 'cd' * 8)
        _r = cli.run(shop + ['env', 'TRACEPARENT'], env=dict(os.environ, TRACEPARENT=_own))
        assert _r.stdout.strip() == _own and case.exchanges[0]['trace_id'] == 'ab' * 16

    def test_off_by_default(self, shop, case):
        assert cli.run(shop + ['env', 'TRACEPARENT']).stdout == '<unset>\n'
        assert case.exchanges[0]['trace_id'] == ''


class TestReport:

    @staticmethod
    def _steps(exchanges):
        import re
        from ipandora.core.report import to_html
        from ipandora.core.report.model import ReportCase, ReportData
        _html = to_html(ReportData(cases=[ReportCase(name='x', status='FAIL', exchanges=exchanges)]))
        return _html, re.findall(r'<details class="step"\s*(open)?>(.*?)</details>', _html, re.S)

    @staticmethod
    def _cli(reason, stderr='', error='', stdout='{"ok": true}'):
        return {'method': 'CLI', 'url': 'shop orders list --json', 'protocol': 'cli', 'status': 0, 'reason': reason,
                'ms': 12, 'request_headers': {'cwd': '/work', 'timeout': '60s'}, 'request_body': None,
                'response_headers': {}, 'response_body': stdout, 'stderr': stderr, 'error': error}

    def test_a_command_shows_its_exit_code_and_both_streams(self):
        _html, _steps = self._steps([self._cli('exit 0'), self._cli('exit 2', stderr='error: <no> such order', stdout=''),
                                     self._cli('timeout', error='命令在 1 秒内没有结束'), self._cli('')])
        assert '命令行 · 4 次请求' in _html
        assert [bool(_o) for _o, _ in _steps] == [False, True, True, False]         # what went wrong is open
        assert 'code-n ok">exit 0<' in _steps[0][1] and 'code-n bad">exit 2<' in _steps[1][1]
        assert 'shop orders list --json' in _steps[0][1] and '标准输出' in _steps[0][1] and '标准错误' not in _steps[0][1]
        assert '标准错误' in _steps[1][1] and 'error: &lt;no&gt; such order' in _steps[1][1] and '没有输出' in _steps[1][1]
        assert '命令在 1 秒内没有结束' in _steps[2][1] and 'code-n ok">未结束<' in _steps[3][1]
        assert all('复制为 curl' not in _b and '运行环境' in _b and '响应头' not in _b and 'cwd: /work' in _b
                   for _, _b in _steps)

    def test_stdin_is_shown_when_there_was_any(self):
        _with = dict(self._cli('exit 0'), request_body='{"id": 1}')
        _, _steps = self._steps([_with, self._cli('exit 0')])
        assert '标准输入' in _steps[0][1] and '标准输入' not in _steps[1][1]

    def test_next_to_http(self):
        _http = {'method': 'GET', 'url': 'https://x.test', 'status': 200, 'reason': 'OK', 'ms': 1,
                 'request_headers': {}, 'request_body': None, 'response_headers': {}, 'response_body': ''}
        _html, _steps = self._steps([_http, self._cli('exit 0')])
        assert 'HTTP / 命令行 · 2 次请求' in _html
        assert '复制为 curl' in _steps[0][1] and '响应头' in _steps[0][1] and '标准输出' not in _steps[0][1]


class TestTrajectory:

    def test_a_command_as_a_tool_call_record(self, shop):
        from ipandora.core.eval import trajectory
        _ok = cli.run(shop + ['say', '--token', 'abc', 'hi']).as_tool()
        assert _ok['kind'] == 'tool' and _ok['name'] == os.path.basename(sys.executable) and _ok['error'] == ''
        assert _ok['args']['argv'][-3:] == ['--token', MASK, 'hi'] and _ok['result'] == '--token abc hi\n'
        _failed = cli.run(shop + ['fail'], mask=['order']).as_tool('shop')
        assert _failed['name'] == 'shop' and _failed['error'] == 'exit 2; stderr: 「reading config | error: no such ' + MASK + '」'
        assert trajectory.validate([_ok, _failed]).ok
        assert trajectory.tool_errors([_ok, _failed]) == {'calls': 2, 'errored': 1, 'rate': 0.5}
        assert cli.run(shop + ['say', 'abc'], mask='abc').as_tool()['result'] == MASK + '\n'
        assert cli.run('echo hi', shell=True).as_tool()['name'] == 'command'


@pytest.mark.skipif(shutil.which('git') is None, reason='git is not installed')
class TestPublicCommands:
    """Commands anyone has, as they are: nothing here was written for the test."""

    @pytest.fixture
    def repo(self, tmp_path):
        _env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                    GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                    GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')

        def _git(*args, **kwargs):
            return cli.run(['git', '-c', 'init.defaultBranch=main'] + list(args), cwd=tmp_path, env=_env, **kwargs)
        assert_all(cli.exit_ok(_git('init', '-q')))
        return _git

    def test_git_version_and_help(self, case):
        _version = cli.run(['git', '--version'])
        _help = cli.run(['git', 'commit', '-h'])
        assert_all(cli.exit_ok(_version), cli.lines(_version).len() == 1, cli.stdout(_version).matches(r'^git version \d+\.\d+'),
                   cli.offers(_help, '--amend', '--message', '--all'))
        assert [_e['url'] for _e in case.exchanges] == ['git --version', 'git commit -h']

    def test_git_status_of_a_repository(self, repo, tmp_path):
        (tmp_path / 'a.txt').write_text('a\n')
        _status = repo('status', '--porcelain')
        assert_all(cli.exit_ok(_status), cli.lines(_status) == ['?? a.txt'], cli.stderr(_status) == '')
        assert_all(cli.exit_ok(repo('add', 'a.txt')), cli.exit_ok(repo('commit', '-q', '-m', 'first')))
        _log = repo('log', '--format={"subject": "%s", "files": 1}')
        assert_all(cli.exit_ok(_log), field(_log, 'subject') == 'first', cli.json_lines(_log).len() == 1)

    def test_git_refusing_is_its_answer(self, repo, case):
        _r = repo('checkout', 'no-such-branch')
        assert_all(cli.exit_is(_r, 1), cli.stderr(_r).contains('no-such-branch'), cli.stdout(_r) == '')
        assert case.exchanges[-1]['reason'] == 'exit 1'
        _finding = classify('t::c', 'failed', failure(cli.exit_ok(_r)))
        assert _finding.category == Category.DEFECT and 'no-such-branch' in failure(cli.exit_ok(_r))

    def test_python_reading_stdin(self):
        _r = cli.run([sys.executable, '-m', 'json.tool', '--compact'], input='{"a": {"b": [1, 2]}}')
        assert_all(cli.exit_ok(_r), field(_r, 'a.b').len() == 2, cli.stdout(_r) == '{"a":{"b":[1,2]}}\n')
        _bad = cli.run([sys.executable, '-m', 'json.tool'], input='{not json')
        assert_all(cli.exit_is(_bad, 1), cli.stderr(_bad).contains('Expecting property name'))


class TestWhatCR35Found:
    """docs/design/reviews/35-CR35.md: each of these failed before its fix."""
    SECRET = 's3cr3t-Value-91'  # pragma: allowlist secret

    def test_a_credential_that_starts_with_a_dash_is_hidden_too(self):
        assert cli.shown_args(['shop', '--password', '-abc123', 'x']) == ['shop', '--password', MASK, 'x']
        assert cli.shown_args(['shop', '--token', '-v']) == ['shop', '--token', MASK]
        # what follows is plainly another long option: the first one took no value
        assert cli.shown_args(['shop', '--no-password', '--region=eu']) == ['shop', '--no-password', '--region=eu']
        assert cli.shown_args(['shop', '--token', '--verbose', 'x']) == ['shop', '--token', '--verbose', 'x']

    def test_the_password_in_a_url_is_hidden(self, shop, case):
        from ipandora.core.report.redact import redact_text
        assert cli.shown_args(['git', 'clone', 'https://alice:hunter2@example.invalid/r.git']) == [
            'git', 'clone', 'https://alice:{}@example.invalid/r.git'.format(MASK)]
        assert redact_text('postgres://app:pw@db:5432/x and redis://:pw123@cache:6379/0') == \
            'postgres://app:{0}@db:5432/x and redis://:{0}@cache:6379/0'.format(MASK)
        # not a password: a port, a user alone, an address in prose, IPv6
        for _plain in ('http://host:8080/p@x', 'ssh://git@example.invalid/r.git', 'see http://example.invalid: ok@x',
                       'http://[::1]:8080/a@b', 'mailto a:b@c'):
            assert redact_text(_plain) == _plain
        _r = cli.run(shop + ['say', 'cloning', 'https://alice:hunter2@example.invalid/r.git'])
        assert 'hunter2' in _r.stdout
        from ipandora.core.report.builder import _redact_exchange
        assert 'hunter2' not in str(_redact_exchange(case.exchanges[0]))

    def test_masked_values_do_not_eat_the_mask(self, shop, case):
        cli.run(shop + ['say', 'SEE', 'D'], mask=['EE', 'D'])
        assert case.exchanges[0]['response_body'] == 'S{0} {0}\n'.format(MASK)
        assert case.exchanges[0]['url'].endswith('say S{0} {0}'.format(MASK))

    def test_arguments_given_as_an_iterator(self, shop, case):
        _r = cli.run(iter(shop + ['say', 'hi']))
        assert _r.stdout == 'hi\n' and _r.args == shop + ['say', 'hi'] and case.exchanges[0]['url'].endswith('say hi')

    def test_an_exit_code_that_is_not_a_number_is_a_failed_judgement(self):
        for _odd in ('0', None, 0.0, [0]):
            _check = cli.exit_is(cli.Result(['x'], _odd), 0)
            assert not _check.ok and 'expected 0' in _check.expr or 'not the result' in _check.expr, _check

    def test_a_subcommand_is_not_found_in_the_prose(self):
        _help = cli.Result(['shop', '--help'], 0, textwrap.dedent('''\
            usage: shop [--json] {orders,logs} ...

            Commands:
              orders      list and show orders
              logs, log   print the service log
              stock
            '''), '')
        _found = {_c.claim.split()[-1]: _c.ok for _c in cli.offers(
            _help, 'orders', 'logs', 'log', 'stock', 'list', 'show', 'service', 'print', 'usage', 'Commands')}
        assert _found == {'orders': True, 'logs': True, 'log': True, 'stock': True, 'list': False, 'show': False,
                          'service': False, 'print': False, 'usage': False, 'Commands': False}

    def test_an_empty_name_is_not_offered(self):
        _help = cli.Result(['shop', '--help'], 0, 'usage: shop [--json]\n', '')
        _empty, _dashes = cli.offers(_help, '', '--')
        assert not _empty.ok and 'empty' in _empty.expr and not _dashes.ok

    @pytest.mark.skipif(shutil.which('git') is None, reason='git is not installed')
    def test_git_subcommands(self):
        _help = cli.run(['git', '--help'])
        _clone, _commit, _prose = cli.offers(_help, 'clone', 'commit', 'repository')
        assert (_clone.ok, _commit.ok, _prose.ok) == (True, True, False), _help.stdout

    def test_check_true_is_the_tools_answer_whatever_stderr_says(self, shop):
        _tool = [sys.executable, '-c', 'import sys; print("upstream timed out, could not connect", file=sys.stderr); sys.exit(3)']
        with pytest.raises(cli.CommandFailedError) as _e:
            cli.run(_tool, check=True)
        _finding = classify('t::c', 'failed', raised(_e.value))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.MEDIUM), _finding

    def test_a_command_that_could_not_be_started_for_any_reason_is_recorded(self, shop, case):
        with pytest.raises(TypeError):
            cli.run(shop + ['say', 'x'], env=dict(os.environ, RETRIES=3))
        [_ex] = case.exchanges
        assert _ex['reason'] == 'not started' and 'TypeError' in _ex['error']

    def test_a_directory_is_not_a_command(self, tmp_path):
        with pytest.raises(cli.CommandNotExecutableError) as _e:
            cli.run([str(tmp_path)])
        assert '不能执行' in str(_e.value)

    @pytest.mark.parametrize('expected', ['ipandora.core.cli.CommandNotFoundError', 'ipandora.core.rpc.RpcUnavailableError',
                                          'requests.exceptions.ConnectionError'])
    def test_an_error_the_test_expected_and_did_not_get_is_not_the_environment(self, expected):
        _finding = classify('t::c', 'failed', "E   Failed: DID NOT RAISE <class '{}'>".format(expected))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.MEDIUM), _finding
        assert '没有抛出' in _finding.reason

    def test_a_parallel_run_carries_the_same_evidence(self, shop, tmp_path):
        from ipandora.core.runner import run
        _suite = tmp_path / 'suite'
        _suite.mkdir()
        (_suite / 'test_shop.py').write_text(textwrap.dedent('''
            from ipandora.core import cli
            from ipandora.core.assertion import assert_all

            SHOP = {shop!r}

            def test_fail():
                assert_all(cli.exit_ok(cli.run(SHOP + ['fail', '--token', 'abc'])))

            def test_ok():
                assert_all(cli.exit_ok(cli.run(SHOP + ['say', 'x'])))
        ''').format(shop=shop), encoding='utf-8')

        def _evidence(result):
            return sorted((_c.nodeid, [dict(_e, ms=0, request_headers={}) for _e in _c.exchanges]) for _c in result.cases)
        _serial = run(str(_suite), persist=False, quiet=True, baseline='')
        _parallel = run(str(_suite), persist=False, quiet=True, baseline='', workers=2)
        # once failed with the two runs naming the cases from different roots: the runner passed
        # `--output <folder>` as two arguments, and pytest took an existing folder for a path when it
        # decided the rootdir (test/testrunner/test_parallel.py, TestTheCaseNamesDoNotDependOnWhatExists)
        assert [_c.nodeid for _c in _serial.cases] == [_c.nodeid for _c in _parallel.cases], (
            os.getcwd(), str(_suite), [_c.nodeid for _c in _serial.cases], [_c.nodeid for _c in _parallel.cases])
        assert _evidence(_serial) == _evidence(_parallel)
        assert _evidence(_parallel)[0][1][0]['stderr'].endswith('no such order\n')


class TestR5:
    """Gaps mutation testing found (CR35): each of these failed to notice a change to core/cli.py."""

    @staticmethod
    def _plain(check):
        return (check.name, check.ok, check.expr, check.src, check.claim)

    def test_what_the_stream_judgements_are_called(self, shop):
        _r = cli.run(shop + ['echo'], input='{"a": 1}\n')
        assert self._plain(cli.stdout(_r) == 'x') == (
            "stdout == 'x'", False, "stdout = '{\"a\": 1}\\n' (expected 'x')", 'api', "stdout == 'x'")
        assert self._plain(cli.stderr(_r) == 'e') == (
            "stderr == 'e'", False, "stderr = '' (expected 'e')", 'api', "stderr == 'e'")
        assert self._plain(cli.lines(_r) == ['{"a": 1}'])[3:] == ('api', "stdout lines == ['{\"a\": 1}']")
        assert self._plain(cli.json_lines(_r).len() == 1)[3:] == ('api', 'len(stdout json lines) == 1')
        # a name the test gives replaces the generated one, in every judgement
        for _field in (cli.stdout(_r, name='输出'), cli.stderr(_r, name='输出'), cli.lines(_r, name='输出'),
                       cli.json_lines(_r, name='输出')):
            assert (_field == 0).name == '输出'

    def test_what_is_said_when_there_is_nothing_to_judge(self):
        _none = cli.Result(['x'], 0, None, None)
        assert self._plain(cli.stdout(_none, name='n') == '') == (
            'n', False, 'stdout was not captured', 'api', "stdout == ''")
        assert self._plain(cli.stderr(_none) == '')[2:] == ('stderr was not captured', 'api', "stderr == ''")
        assert self._plain(cli.lines(_none, name='n') == []) == (
            'n', False, 'stdout was not captured', 'api', 'stdout lines == []')
        assert self._plain(cli.json_lines(_none, name='n') == []) == (
            'n', False, 'stdout was not captured', 'api', 'stdout json lines == []')
        assert self._plain(cli.lines(object()) == [])[2] == 'stdout was not captured'

    def test_a_line_that_is_not_json_is_quoted_up_to_a_length(self):
        _r = cli.Result(['x'], 0, '{"ok": 1}\n' + 'y' * 300 + '\n', '')
        _check = cli.json_lines(_r, name='n') == []
        assert (_check.name, _check.ok, _check.src, _check.claim) == ('n', False, 'api', 'stdout json lines == []')
        assert _check.expr == "line 2 of stdout is not JSON (Expecting value: line 1 column 1 (char 0)): '{}'".format('y' * 120)

    def test_what_an_offer_says(self):
        _help = cli.Result(['shop', '--help'], 0, 'usage: shop [--json]', 'see also --yaml', command='shop --help')
        _json, _yaml, _xml = cli.offers(_help, '--json', '--yaml', '--xml')
        assert self._plain(_json) == ('帮助里列出 --json', True, '--json is in the help of: shop --help', 'schema',
                                      'help lists --json')
        assert _yaml.ok and self._plain(_xml)[1:3] == (False, '--xml is not in the help of: shop --help')
        # stdout and stderr are two texts: a name is not made of the end of one and the start of the other
        _split = cli.Result(['x'], 0, 'usage: x --js', 'on')
        assert not cli.offers(_split, '--json')[0].ok and cli.offers(_split, '--js')[0].ok
        assert cli.offers(cli.Result(['x'], 0, '--json', ''), '--json')[0].expr == '--json is in the help of: the command'
        assert cli.offers(object(), '--json')[0].expr == '--json is not in the help of: the command'

    def test_a_result_without_a_command_line(self):
        assert repr(cli.Result(['x'], 3)) == 'Result(command: exit 3)'
        assert cli.Result(['x'], 0).ms == 0.0 and cli.Result(['x'], 0).shown == []

    @pytest.mark.skipif(not POSIX, reason='permission bits')
    def test_the_original_error_is_kept(self, tmp_path):
        _file = tmp_path / 'tool'
        _file.write_text('#!/bin/sh\n')
        _file.chmod(0o644)
        with pytest.raises(cli.CommandNotExecutableError) as _e:
            cli.run([str(_file)])
        import errno
        assert (_e.value.errno, _e.value.filename) == (errno.EACCES, str(_file)) and _e.value.strerror
        assert isinstance(_e.value.__cause__, PermissionError) and not isinstance(_e.value.__cause__, cli.CommandNotExecutableError)
        with pytest.raises(cli.CommandNotFoundError) as _e:
            cli.run(['no-such-tool-ipandora'])
        assert (_e.value.errno, _e.value.filename) == (errno.ENOENT, 'no-such-tool-ipandora') and _e.value.strerror
        assert type(_e.value.__cause__) is FileNotFoundError

    def test_what_the_exceptions_carry(self, shop):
        with pytest.raises(cli.CommandFailedError) as _e:
            cli.run(shop + ['fail'], check=True)
        _err = _e.value
        assert _err.cmd == shop + ['fail'] and _err.output == '' and _err.stdout == ''
        assert _err.stderr.endswith('no such order\n') and _err.returncode == 2
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run(shop + ['sleep', '30'], timeout=0.5)
        assert _e.value.cmd == shop + ['sleep', '30'] and _e.value.timeout == 0.5

    def test_what_is_said_of_an_empty_name(self):
        _help = cli.Result(['shop', '--help'], 0, 'usage: shop [--json] [--]\n', '')
        _empty, _dashes, _spaces = cli.offers(_help, '', '--', ' ')
        assert self._plain(_empty) == ('帮助里列出 ', False, "an empty name ('') is not something a tool offers", 'schema',
                                       'help lists ')
        assert _dashes.expr == "an empty name ('--') is not something a tool offers"
        assert _spaces.expr == "an empty name (' ') is not something a tool offers"

    def test_what_the_exit_judgements_are_called(self, shop):
        _ok, _failed = cli.run(shop + ['say', 'x']), cli.run(shop + ['noise', '0'])
        _failed.returncode = 1
        assert self._plain(cli.exit_ok(_ok)) == ('命令成功（退出码 0）', True, 'exit code = 0 (expected 0)', 'api',
                                                 'exit code == 0')
        assert self._plain(cli.exit_is(_ok, 2)) == ('退出码为 2', False, 'exit code = 0 (expected 2); stderr: 「said x」',
                                                    'api', 'exit code == 2')
        assert cli.exit_ok(_ok, name='n').name == 'n' and cli.exit_is(_ok, 0, name='n').name == 'n'
        # nothing on stderr: nothing quoted
        assert cli.exit_ok(_failed).expr == 'exit code = 1 (expected 0)'
        assert cli.exit_ok(object()).expr == 'no exit code: not the result of a command (object)'
        assert cli.exit_is(cli.Result(['x'], '0'), 0).expr == "exit code = '0', not a number (expected 0)"

    def test_how_much_of_stderr_a_failed_judgement_quotes(self):
        def _expr(stderr):
            return cli.exit_ok(cli.Result(['x'], 1, '', stderr)).expr[len('exit code = 1 (expected 0)'):]
        assert _expr('one\ntwo\n\nthree\n  four  \n') == '; stderr: 「two | three | four」'     # the last three lines
        assert _expr('y' * cli.STDERR_SHOWN) == '; stderr: 「' + 'y' * cli.STDERR_SHOWN + '」'            # just fits
        assert _expr('x' + 'y' * cli.STDERR_SHOWN) == '; stderr: 「…' + 'y' * cli.STDERR_SHOWN + '」'     # one more: the end of it
        assert cli.STDERR_SHOWN == 300

    def test_what_is_shown_of_arguments_and_commands(self, shop, case):
        import pathlib
        assert cli.shown_args([pathlib.Path('/opt') / 'tool', 'x']) == [os.path.join('/opt', 'tool'), 'x']
        # `--token=abc` carries its value: the word after it is not one
        assert cli.shown_args(['t', '--token=abc', 'visible']) == ['t', '--token=' + MASK, 'visible']  # pragma: allowlist secret
        # one string is one word unless it is said to be a shell command
        assert cli.shown_command('two words') == "'two words'"
        assert cli.shown_command('echo token=abc', one_string=True) == 'echo token=' + MASK
        assert cli.shown_command(['a', 'b c'], one_string=True) == "a 'b c'"
        _r = cli.run(shop + ['say', 'abc'], mask=['abc'])
        assert _r.shown[-1] == MASK and _r.as_tool()['args']['argv'][-1] == MASK

    @pytest.mark.skipif(not POSIX, reason='a command that is everywhere')
    def test_a_command_given_as_one_word(self):
        _r = cli.run('true')
        assert _r.returncode == 0 and _r.shown == ['true'] and _r.as_tool()['name'] == 'true'
        with pytest.raises(cli.CommandNotFoundError) as _e:
            cli.run('no-such-tool-ipandora')
        assert "'no-such-tool-ipandora'" in str(_e.value)

    def test_variables_taken_away_alone(self, shop, case):
        _env = dict(os.environ)
        _gone = next(_k for _k in _env if _k not in ('PATH', 'SYSTEMROOT'))
        del _env[_gone]
        cli.run(shop + ['say', 'x'], env=_env)
        assert case.exchanges[0]['request_headers']['env'] == '去掉 1 个'

    def test_text_or_bytes_as_subprocess_decides(self, shop):
        assert cli.run(shop + ['bytes'], universal_newlines=False).stdout == b'ok \xff\xfe end'
        assert cli.run(shop + ['bytes'], universal_newlines=True).stdout == 'ok \ufffd\ufffd end'
        # an encoding or an error handler means text, as in subprocess
        assert cli.run(shop + ['bytes'], text=False, encoding='latin-1').stdout == 'ok \xff\xfe end'
        assert cli.run(shop + ['bytes'], text=False, errors='ignore').stdout == 'ok  end'
        assert cli.run(shop + ['bytes'], encoding='latin-1', errors='strict').stdout == 'ok \xff\xfe end'

    @pytest.mark.skipif(not POSIX, reason='file descriptors')
    def test_stdin_is_closed_whatever_this_process_has(self, shop):
        # give this process a stdin that never ends: the command must not inherit it
        _read, _write = os.pipe()
        _saved = os.dup(0)
        os.dup2(_read, 0)
        try:
            assert cli.run(shop + ['stdin'], timeout=20).stdout == 'null\n'
            assert cli.run(shop + ['stdin'], stdin=_read, timeout=20).stdout == 'not null\n'      # unless the test says
        finally:
            os.dup2(_saved, 0)
            for _fd in (_saved, _read, _write):
                os.close(_fd)

    @pytest.mark.skipif(not POSIX, reason='process groups')
    def test_what_is_read_after_the_kill_when_something_still_holds_the_pipes(self, shop, monkeypatch):
        # Only the command is killed (no session of its own); what it started writes later. The margins are
        # wide on purpose -- the write a second after the kill, the wait for it eight more: on a loaded machine
        # the grandchild started late, wrote after a 3-second wait had ended, and the test failed by itself.
        # The grandchildren are stopped by a mark of this run's own: stopping them by what every copy of this
        # test runs killed the grandchild of another run of the suite on the same machine, in its 2-second
        # wait, and that run read b'spawned\n' alone (A4 of decision 33).
        _mark = 'late-' + uuid.uuid4().hex
        monkeypatch.setattr(cli, 'KILL_GRACE', 9.0)
        try:
            with pytest.raises(cli.CommandTimeoutError) as _e:
                cli.run(shop + ['late', '2', _mark], timeout=1, start_new_session=False)
            assert _e.value.output == 'spawned\nlate \ufffd\n' and _e.value.stderr == 'warned\nlate too\n'
            with pytest.raises(cli.CommandTimeoutError) as _e:
                cli.run(shop + ['late', '2', _mark], timeout=1, start_new_session=False, text=False)
            assert _e.value.output == b'spawned\nlate \xff\n' and _e.value.stderr == b'warned\nlate too\n'
        finally:
            subprocess.run(['pkill', '-f', _mark], check=False)

    @pytest.mark.skipif(not POSIX, reason='signals')
    def test_what_a_timeout_carries(self, shop, case):
        _args = shop + ['sleep', '30', '--token', 'abc']
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run(_args, timeout=0.5)
        _result = _e.value.result
        assert _result.args == _args and _result.returncode == -signal.SIGKILL
        assert _result.command == case.exchanges[0]['url'] and _result.command.endswith('sleep 30 --token ' + MASK)
        assert _result.shown[-4:] == ['sleep', '30', '--token', MASK] and _result.ms >= 500
        assert repr(_result).endswith('sleep 30 --token {}: signal SIGKILL)'.format(MASK))
        assert case.exchanges[0]['status'] == -signal.SIGKILL and case.exchanges[0]['ms'] == _result.ms

    @pytest.mark.skipif(not POSIX, reason='permission bits')
    def test_what_is_recorded_of_a_command_that_did_not_start(self, shop, tmp_path, case):
        _file = tmp_path / 'tool'
        _file.write_text('#!/bin/sh\n')
        _file.chmod(0o644)
        with pytest.raises(cli.CommandNotExecutableError) as _e:
            cli.run([str(_file), '--now'])
        assert str(_e.value) == '命令没有启动：{!r} 不能执行（没有执行权限，或不是可执行文件）'.format(str(_file))
        assert case.exchanges[0]['error'] == str(_e.value) and case.exchanges[0]['ms'] > 0
        # an error of the system's that is not about the command: as the system words it
        with pytest.raises(FileNotFoundError) as _e:
            cli.run(shop + ['cwd'], cwd=tmp_path / 'nowhere')
        assert case.exchanges[1]['error'] == str(_e.value) and case.exchanges[1]['error'].startswith('[Errno 2]')
        # an error that is the call's own mistake: with its type
        with pytest.raises(TypeError) as _e:
            cli.run(shop + ['say', 'x'], env=dict(os.environ, RETRIES=3))
        assert case.exchanges[2]['error'] == 'TypeError: {}'.format(_e.value)
        # a shell command has no first argument to name: the command line is what is named
        with pytest.raises(FileNotFoundError):
            cli.run('echo hi', shell=True, cwd=tmp_path / 'nowhere')
        assert case.exchanges[3]['reason'] == 'not started'

    def test_a_call_that_breaks_off_leaves_no_command_running(self, shop, case):
        _started = time.monotonic()
        with pytest.raises(TypeError):                                  # text for a command read as bytes
            cli.run(shop + ['sleep', '30'], input='text', text=False)
        assert time.monotonic() - _started < 4                          # killed, not waited for
        [_ex] = case.exchanges
        assert _ex['reason'] == 'interrupted' and _ex['error'].startswith('TypeError: ') and len(_ex['error']) > 15
        assert _ex['ms'] > 0

    def test_stderr_quoted_in_an_error_has_no_masked_value(self):
        _secret = 's3cr3t-Value-91'  # pragma: allowlist secret
        _says = 'import sys, time; sys.stderr.write("denied for " + sys.argv[1]); sys.stderr.flush(); '
        with pytest.raises(cli.CommandFailedError) as _e:
            cli.run([sys.executable, '-c', _says + 'sys.exit(3)', _secret], check=True, mask=[_secret])
        assert _secret not in str(_e.value) and str(_e.value).endswith('; stderr: 「denied for ' + MASK + '」')
        with pytest.raises(cli.CommandTimeoutError) as _e:
            cli.run([sys.executable, '-c', _says + 'time.sleep(30)', _secret], timeout=1, mask=[_secret])
        assert _secret not in str(_e.value) and str(_e.value).endswith('; stderr: 「denied for ' + MASK + '」')
        # the result a timeout carries is judged like any other: what a judgement quotes of it is masked too
        assert cli.exit_ok(_e.value.result).expr.endswith('; stderr: 「denied for ' + MASK + '」')
        assert cli.seen(_e.value.result, 'stderr') == 'denied for ' + MASK

    def test_output_that_was_not_captured_is_empty_in_the_evidence(self, shop, case):
        cli.run(shop + ['say', 'x'], capture_output=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert (case.exchanges[0]['response_body'], case.exchanges[0]['stderr']) == ('', '')

