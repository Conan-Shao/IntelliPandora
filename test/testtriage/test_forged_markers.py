# -*- coding: utf-8 -*-
"""
@File  : test_forged_markers.py
@Time  : 2027-01-02

Whose fault a failure is has to be read from what the framework and Python say, not from what the system under test
answers (docs/design/decisions/37 §A4). Triage looked for its own markers anywhere in the message: a service that
answered "ipandora: login failed" had its wrong value put down to the account, and 11 of these 17 answers moved a
defect to the environment, the data or the test code.
"""
import pytest

from ipandora.core.runner import run
from ipandora.core.triage import Category, triage
from ipandora.core.triage import rules as R

ANSWERS = {
    'login': 'ipandora: login failed: bad account',
    'stack': 'ipandora: environment did not start: db',
    'resource': R.RESOURCE_WAIT_MARKER + ' x',
    'exit': 'os._exit(0) ' + R.EXIT_CALLED_MARKER,
    'ended': '这条用例运行的时候，进程被 SIGKILL 结束',
    'timeout': 'Timeout (>5.0s) from pytest-timeout',
    'xpass': '[XPASS(strict)]',
    'unasserted': R.UNASSERTED_MARKER,
    'perf': '性能采集失败：x',
    'a11y': '无障碍检查失败：x',
    'browser': "Executable doesn't exist at /x",
    'connection': 'ConnectionError: refused',
    'connection on a line': 'x\nConnectionError: refused',
    'judgement': 'x\n  [FAIL] shape (schema) | at root: no key a',
    'command': 'CommandNotStartedError: x',
    'worker': "x\nworker 'gw0' crashed while running t",
    'expect': 'x\nAssertionError: Locator expected',
}

SUITE = '''
import pytest
from ipandora.core.assertion import assert_all, that
ANSWERS = %r
every = pytest.mark.parametrize('name', sorted(ANSWERS))

@every
def test_judged(name):
    assert_all(that(ANSWERS[name], 'message') == 'fine')

@every
def test_plain(name):
    assert ANSWERS[name] == 'fine'

@every
def test_inside(name):
    assert_all(that({'a': ANSWERS[name]}, 'body').contains('zz'))

@every
def test_raised(name):
    raise ValueError('the answer was not JSON: ' + ANSWERS[name])

@pytest.mark.parametrize('error', [ConnectionError, ConnectionRefusedError])
def test_really(error):
    assert 1 == 1
    raise error('refused')
''' % ANSWERS


@pytest.fixture(scope='module')
def verdicts(tmp_path_factory):
    _dir = tmp_path_factory.mktemp('forged')
    (_dir / 'pytest.ini').write_text('[pytest]\n', encoding='utf-8')
    (_dir / 'test_forged_suite.py').write_text(SUITE, encoding='utf-8')
    _findings = triage(run(str(_dir / 'test_forged_suite.py'), quiet=True, persist=False, baseline='')).findings
    return {_f.nodeid.split('::')[1]: _f for _f in _findings}


@pytest.mark.parametrize('name', sorted(ANSWERS))
def test_an_answer_does_not_decide_whose_fault_it_is(verdicts, name):
    for _how in ('judged', 'plain', 'inside'):
        _f = verdicts['test_{}[{}]'.format(_how, name)]
        assert _f.category == Category.DEFECT, (_how, _f.reason)


@pytest.mark.parametrize('name', sorted(set(ANSWERS) - {'connection', 'connection on a line'}))
def test_nor_when_the_test_raises_it(verdicts, name):
    assert verdicts['test_raised[{}]'.format(name)].category == Category.UNKNOWN


def test_what_is_still_taken_at_its_word(verdicts):
    """
    A client's own error around a transport one reads the same as this, and says so in nothing but its text:
    `ApiError: GET /a: ConnectionError: refused`. Written down in docs/guide/agents.md.
    """
    assert verdicts['test_raised[connection]'].category == Category.ENVIRONMENT


@pytest.mark.parametrize('error', ['ConnectionError', 'ConnectionRefusedError'])
def test_the_real_ones_are_still_the_environments(verdicts, error):
    assert verdicts['test_really[{}]'.format(error)].category == Category.ENVIRONMENT


SECRET = 'ghp_' + 'a1B2' * 9   # pragma: allowlist secret


@pytest.mark.parametrize('before', range(150, 201, 10))
@pytest.mark.parametrize('outcome, message', [
    ('skipped', '{}'), ('failed', R.PERF_FAILED_MARKER + '：' + R.PERF_LOAD_MARKER + '：{}'),
    ('failed', R.PERF_FAILED_MARKER + '：' + R.PERF_ERROR_PAGE_MARKER + '：{}'),
    ('failed', R.PERF_FAILED_MARKER + '：{}'), ('failed', R.A11Y_FAILED_MARKER + '：{}'), ('error', R.STACK_MARKER + ': {}')])
def test_what_a_reason_quotes_is_masked_before_it_is_cut(outcome, message, before):
    _reason = R.classify('t.py::c', outcome, message.format('x' * before + ' ' + SECRET)).reason
    assert 'xxx' in _reason and 'ghp_' not in _reason
