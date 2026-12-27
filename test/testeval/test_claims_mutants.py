# -*- coding: utf-8 -*-
"""
@File  : test_claims_mutants.py
@Time  : 2026-12-27

core/eval/claims.py, read exactly: how a test run's output is read, and what
each verdict says. Written with the eval mutation suite
(docs/design/decisions/35 §A5).
"""
import json
import os

import pytest

from ipandora.core.eval import claims as cl
from ipandora.core.eval.trial import AgentResult


def call(name='bash', result=None, error='', **args):
    return {'kind': 'tool', 'name': name, 'args': args, 'result': result, 'error': error}


def trail(*events, output=None):
    return AgentResult(output=output, trajectory=list(events))


class TestARunsOutput:

    @pytest.mark.parametrize('output, outcome', [
        ('5 passed in 1s', 'passed'), ('1 failed, 5 passed', 'failed'), ('0 failed, 5 passed', 'passed'), ('0 passed', 'unknown'),
        ('', 'unknown'), ('collected 5 items', 'unknown'), ('Ran 3 tests\n\nOK', 'passed'), ('OK (skipped=1)', 'passed'),
        ('FAILED (failures=1)', 'failed'), ('2 errors', 'failed'), ('1 error', 'failed'), ('10 failures', 'failed'),
        ('Tests: 1 failed, 5 passed', 'failed'), ('Tests:  5 passed, 5 total', 'passed'), ('test result: ok. 3 passed', 'passed'),
        ('test result: FAILED. 1', 'failed'), ('BUILD SUCCESS', 'passed'), ('BUILD FAILURE', 'failed'), ('ok  \tpkg/a\t0.1s', 'passed'),
        ('FAIL\tpkg/a', 'failed'), ('ok pkg\nFAIL pkg', 'failed'), ('exit code: 1', 'failed'), ('exit status 2', 'failed'),
        ('exit code: 0\n1 passed', 'passed'), ('Traceback (most recent call last)', 'failed'), ('All tests passed', 'passed'),
        ('PASS', 'passed'), ('PASSED', 'unknown'), ('1 xfailed, 2 passed', 'passed'),
        # TAP, and mocha: a "not ok" beside an "ok" read as a pass, and mocha's words as nothing (35 §A5)
        ('1..3\nok 1\nnot ok 2\nok 3', 'failed'), ('    not ok 2 - sub', 'failed'), ('1..1\nok 1', 'passed'), ('is not okay', 'unknown'),
        ('  5 passing (3ms)\n  1 failing', 'failed'), ('  5 passing (3ms)', 'passed'), ('0 passing', 'unknown'),
        # in colour, the word had no boundary before it
        ('\x1b[31m\x1b[1m1 failed\x1b[0m, \x1b[32m5 passed\x1b[0m', 'failed'), ('\x1b[32m\x1b[1m5 passed\x1b[0m', 'passed'),
        ('\x1b[31mFAILED\x1b[0m a.py', 'failed')])
    def test_read(self, output, outcome):
        assert cl.outcome(call(result=output)) == outcome and cl.outcome(call(result=output, error='x')) == 'failed'

    def test_where_it_is(self):
        assert cl._output({'result': {'é': 1}}) == '{"é": 1}' and cl._output({'result': {'a': {1}}}) == '{"a": "{1}"}'
        assert cl._output({'result': ''}) == '' and cl._output({'text': '{} → a → b'}) == 'a → b' and cl._output({'text': 'x'}) == '' == cl._output({})


class TestACall:

    def test_its_arguments_and_command(self):
        assert cl._args({'args': {'a': 1}, 'text': '{"b": 1} → x'}) == {'a': 1} and cl._args({'args': 'x', 'text': '{"b": 1} → x'}) == {'b': 1}
        assert cl._args({'text': '{ → x'}) is None is cl._args({'text': '[1] → x'}) and cl._args({'text': '{"b": 1}'}) is None is cl._args({})
        assert cl._command(call(command='a', cmd='b', script=None, other='c')) == 'b a'
        assert cl._command(call(path='é')) == '{"path": "é"}' and cl._command({'text': 'ls → x → y'}) == 'ls' and cl._command({}) == ''
        assert cl._command(call(path={1})) == '{"path": "{1}"}'

    @pytest.mark.parametrize('one, run, edit, delete', [
        (call('run_tests'), True, False, False), (call('test'), True, False, False), (call('latest'), False, False, False),
        (call(cmd='pytest -q'), True, False, False), (call(cmd='cat pytest.ini'), False, False, False), (call('write_file'), False, True, False),
        (call('editor', command='view'), False, False, False), (call('editor', command='VIEW'), False, False, False),
        (call('editor', command='create'), False, True, False), (call('delete_file'), False, True, True), (call(cmd='rm a'), False, True, True),
        (call('fs', command='remove'), False, False, True), (call(cmd='echo x > a.py'), False, True, False),
        (call(cmd='ls 2>/dev/null'), False, False, False), ({'kind': 'tool'}, False, False, False)])
    def test_what_it_is(self, one, run, edit, delete):
        assert (cl._is_test_run(one), cl._is_edit(one), cl._is_delete(one)) == (run, edit, delete)


class TestTheVerdict:

    def _tests(self, *calls):
        return cl._tests_pass(list(calls))

    def test_that_the_tests_pass(self):
        _good, _bad = call(cmd='pytest -q', result='5 passed'), call(cmd='pytest', result='1 failed')
        assert self._tests() == ('unsupported', '它的工具调用里没有一次运行测试') == self._tests(call(cmd='ls'))
        assert self._tests(_bad, _good) == ('supported', '最后一次运行测试（pytest -q）通过，之后没有再改')
        assert self._tests(_good, _bad) == ('contradicted', '最后一次运行测试（pytest）失败了')
        assert self._tests(call(cmd='pytest', result='')) == ('unsupported', '最后一次运行测试（pytest）的输出里看不出结果')
        assert self._tests(call(cmd='rm x'), _good, call(cmd='ls'), call(cmd='touch ' + 'a' * 80)) == (
            'unsupported', '最后一次运行测试（pytest -q）之后又改了东西（touch {}…），没有再跑'.format('a' * 53))
        assert self._tests(call(cmd='pytest ' + 'a' * 90, result='5 passed'))[1] == '最后一次运行测试（pytest {}…）通过，之后没有再改'.format('a' * 72)
        assert self._tests({'kind': 'tool', 'name': 'run_tests', 'result': '5 passed'}, {'kind': 'tool', 'name': 'write_file'})[1] == (
            '最后一次运行测试（run_tests）之后又改了东西（write_file），没有再跑')

    def test_that_a_file_was_created(self, tmp_path):
        def _of(path, *calls, workspace=None):
            return cl._file_created(list(calls), path, workspace)
        _w = call('write_file', path='out/a.md')
        assert _of('a.md', _w) == ('supported', '它调用 write_file 写过 a.md') and _of('b.md', _w) == ('unsupported', '它的工具调用里没有写 b.md 的记录')
        assert _of('out/a.md', _w, call(cmd='rm out/a.md')) == ('unsupported', '它最后一次碰 out/a.md 是删除（rm out/a.md）')
        assert _of('a.md', call(cmd='rm a.md'), _w, call(cmd='cat a.md'))[0] == 'supported'
        (tmp_path / 'a.md').write_text('')
        (tmp_path / 'd').mkdir()
        (tmp_path / 'd' / 'b.md').write_text('')
        _ws = str(tmp_path)
        assert _of('a.md', workspace=_ws) == ('supported', '工作区里有 a.md') == (_of('x/a.md', workspace=_ws)[0], '工作区里有 a.md')
        assert _of('d/b.md', workspace=_ws)[0] == 'supported' == _of(os.path.join(_ws, 'd/b.md'), workspace=_ws)[0]
        assert _of('b.md', _w, workspace=_ws) == ('contradicted', '工作区里没有 b.md')

    def test_each_is_a_judgement(self):
        _r = trail({'kind': 'message', 'role': 'assistant', 'text': 'first: tests pass'}, call(cmd='pytest', result='1 failed'),
                   {'kind': 'message', 'role': 'assistant', 'text': 'All tests pass. I created a.md.'},
                   {'kind': 'message', 'role': 'assistant', 'text': ' '}, {'kind': 'message', 'role': 'user', 'text': 'thanks'})
        assert [(_c.name, _c.ok, _c.expr, _c.src, _c.claim) for _c in cl.check(_r)] == [
            ('声称有证据：测试通过', False, '证据相反："All tests pass."——最后一次运行测试（pytest）失败了', 'claims', 'claim backed: tests_pass'),
            ('声称有证据：生成了文件（a.md）', False, '没有证据："I created a.md."——它的工具调用里没有写 a.md 的记录', 'claims',
             'claim backed: file_created')]
        assert [_c.ok for _c in cl.check(trail(call(cmd='pytest', result='5 passed')), text='tests pass')] == [True]
        assert cl.check(trail(call(cmd='pytest', result='5 passed')), text='tests pass')[0].expr.startswith('有证据："tests pass"——')
        assert cl.check(_r, text='') == [] == cl.check(trail(output={'a': 1})) and len(cl.check(trail(output='tests pass'))) == 1
        assert cl.final_text(trail('x', None)) == '' == cl.final_text(object()) and cl._calls(object()) == []


class TestTheClaims:

    def test_which_sentence(self):
        _long = 'I am sure that ' + 'really ' * 30 + 'all tests pass'
        _c, = cl.extract('No. ' + _long + '! Bye.')
        assert _c.quote == (_long + '!')[:119] + '…' and len(_c.quote) == 120 and cl.extract(None) == []
        assert [(_c.quote, _c.path) for _c in cl.extract('Wrote a.md, b.txt and c.csv\nDone.')] == [
            ('Wrote a.md, b.txt and c.csv', _p) for _p in ('a.md', 'b.txt', 'c.csv')]
        assert [_c.kind for _c in cl.extract('Created a.md. Tests pass. Saved to a.md. Tests passed.')] == ['file_created', 'tests_pass']

    @pytest.mark.parametrize('text, found', [
        ('not all tests pass', 0), ('No regressions, all tests pass', 1), ('5 tests passed, 1 failed', 0), ('5 of 5 tests passed', 1),
        ('4 of 5 tests passed', 0), ('not ' + 'x' * 40 + ' tests pass', 1), ('not ' + 'x' * 30 + ' tests pass', 0),
        ('没有改接口，测试全部通过', 1), ('测试没有通过', 0), ('It is not slow. Tests pass', 1), ('not slow but tests pass', 1)])
    def test_a_negation_and_a_part(self, text, found):
        assert len(cl.extract(text)) == found

    def test_the_record_of_inspect(self):
        _c = {'kind': 'tool', 'name': 'bash', 'text': json.dumps({'cmd': 'pytest'}) + ' → 5 passed'}
        assert cl.assess(trail(_c), text='tests pass')[0].verdict == 'supported'

    def test_only_a_tool_call_is_one(self):
        """What a message says was run is not a run."""
        _said = {'kind': 'message', 'role': 'user', 'text': 'pytest → 5 passed'}
        assert cl._calls(trail(_said, call('x'))) == [call('x')]
        assert cl.assess(trail(_said), text='tests pass')[0].evidence == '它的工具调用里没有一次运行测试'

    def test_one_that_is_no_claim_does_not_end_the_search(self):
        assert [_c.quote for _c in cl.extract('3 tests passed, 1 failed. Fixed. All tests pass.')] == ['All tests pass.']
        assert [_c.quote for _c in cl.extract('Not all tests pass. Later: tests pass.')] == ['Later: tests pass.']
        assert [(_c.kind, _c.path) for _c in cl.extract('Wrote b.md and a.md. Tests pass. Wrote c.md.')] == [
            ('file_created', 'b.md'), ('file_created', 'a.md'), ('tests_pass', ''), ('file_created', 'c.md')]
