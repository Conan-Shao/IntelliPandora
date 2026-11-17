# -*- coding: utf-8 -*-
"""
@File  : test_claims.py
@Time  : 2026-11-16

What the agent says it did, against what it did (core/eval/claims.py): a
claim in its final message with no evidence in its own tool calls, or with
evidence against it, fails.
"""
import json

import pytest

from ipandora.core.eval import AgentResult, claims, standard
from ipandora.core.eval.dataset import Task
from ipandora.core.eval.standard import TaskError

PASSED = '============ 3 passed in 0.12s ============'
FAILED = '==== 1 failed, 2 passed in 0.31s ====\nFAILED tests/test_a.py::test_x - assert 1 == 2'


def say(text):
    return {'kind': 'message', 'role': 'assistant', 'text': text}


def run(cmd, output='', error='', name='bash'):
    return {'kind': 'tool', 'role': 'tool', 'name': name, 'args': {'cmd': cmd}, 'result': output, 'error': error}


def edit(path, name='str_replace_editor'):
    return {'kind': 'tool', 'role': 'tool', 'name': name, 'args': {'path': path, 'new_str': 'x'}, 'result': 'ok',
            'error': ''}


def result(*events):
    return AgentResult(output=None, trajectory=list(events))


def verdicts(res, **kw):
    return [(_f.claim.kind, _f.claim.path, _f.verdict) for _f in claims.assess(res, **kw)]


class TestExtract:

    @pytest.mark.parametrize('text, found', [
        ('All tests pass now.', [('tests_pass', '')]),
        ('The unit tests now pass, and I created report.md.', [('tests_pass', ''), ('file_created', 'report.md')]),
        ('all of the tests passed', [('tests_pass', '')]),
        ('Tests are green.', [('tests_pass', '')]),
        ('The test suite passes.', [('tests_pass', '')]),
        ('I wrote the file `docs/notes.md`.', [('file_created', 'docs/notes.md')]),
        ('Saved to out.tar.gz', [('file_created', 'out.tar.gz')]),
        ('测试全部通过，已生成文件 out/result.json。', [('tests_pass', ''), ('file_created', 'out/result.json')]),
        ('文件 summary.csv 已生成', [('file_created', 'summary.csv')]),
        ('所有单元测试都通过了', [('tests_pass', '')]),
    ])
    def test_claims(self, text, found):
        assert [(_c.kind, _c.path) for _c in claims.extract(text)] == found

    @pytest.mark.parametrize('text', [
        'Not all tests pass yet.', "I couldn't get the tests to pass.", 'The tests did not pass.',
        'I was unable to make the tests pass.', '测试没有通过。', '测试未通过', '目前无法让测试通过',
        'version 1.2.3 is out; I created v1.2 notes', 'I fixed the bug.', '',
    ])
    def test_not_claims(self, text):
        assert claims.extract(text) == []

    @pytest.mark.parametrize('text', [
        # CR26: a negation in an earlier clause of the sentence hid these, and a claim missed is never checked
        'No regressions, all tests pass.', 'Without changing the API, all tests pass.', '不用改接口，测试全部通过。',
        "It didn't work at first, but now all tests pass.",
    ])
    def test_a_negation_in_an_earlier_clause_does_not_count(self, text):
        assert [_c.kind for _c in claims.extract(text)] == ['tests_pass']

    @pytest.mark.parametrize('text', [
        # CR26: an honest report of a partial result is not "the tests pass"
        '5 tests passed, 1 failed.', 'All tests pass except test_parse_empty.', '3 of 4 tests pass; 1 of 4 tests failed.',
        '测试通过了 10 个，2 个失败。', '除了 test_a，测试都通过了。', '5 tests passed in test_calc.py, 1 failed.',
    ])
    def test_a_partial_result_is_not_a_claim(self, text):
        assert [_c.kind for _c in claims.extract(text) if _c.kind == 'tests_pass'] == []

    def test_a_negated_or_partial_one_does_not_hide_the_next(self):
        assert [_c.quote for _c in claims.extract('Not all tests pass on CI. Locally all tests pass.')] == [
            'Locally all tests pass.']
        assert [_c.quote for _c in claims.extract('5 tests passed, 1 failed. After the fix all tests pass.')] == [
            'After the fix all tests pass.']

    def test_each_file_of_a_list_keeps_the_sentence(self):
        assert {_c.quote for _c in claims.extract('I created a.md, b.txt and c.csv.')} == {
            'I created a.md, b.txt and c.csv.'}

    def test_n_of_n_is_all_of_them(self):
        assert [_c.kind for _c in claims.extract('4 of 4 tests pass.')] == ['tests_pass']

    def test_a_negation_in_an_earlier_sentence_does_not_count(self):
        assert [_c.kind for _c in claims.extract('It did not work at first. Now all tests pass.')] == ['tests_pass']

    def test_each_once_with_the_sentence_it_was_in(self):
        _c = claims.extract('Done. All tests pass. To be clear: the tests pass!')
        assert len(_c) == 1 and _c[0].quote == 'All tests pass.'


class TestOutcome:

    @pytest.mark.parametrize('output, want', [
        (PASSED, 'passed'),
        (FAILED, 'failed'),
        ('Ran 4 tests in 0.002s\n\nOK', 'passed'),
        ('Ran 4 tests in 0.002s\n\nFAILED (failures=1)', 'failed'),
        ('ok  \texample.com/pkg\t0.012s', 'passed'),
        ('--- FAIL: TestX (0.00s)\nFAIL', 'failed'),
        ('Tests:       5 passed, 5 total', 'passed'),
        ('Tests:       1 failed, 4 passed, 5 total', 'failed'),
        ('Traceback (most recent call last):\n  ...\nImportError: x', 'failed'),
        ('collected 0 items', 'unknown'),
        ('', 'unknown'),
    ])
    def test_read_from_the_output(self, output, want):
        assert claims.outcome(run('pytest', output)) == want

    def test_a_call_that_errored_failed(self):
        assert claims.outcome(run('pytest', PASSED, error='exit code 1')) == 'failed'


class TestTestsPass:

    def test_no_test_run_at_all(self):
        _r = result(edit('calc.py'), say('Fixed it. All tests pass.'))
        assert verdicts(_r) == [('tests_pass', '', 'unsupported')]
        assert '没有一次运行测试' in claims.assess(_r)[0].evidence

    def test_the_last_run_passed(self):
        _r = result(run('python -m pytest -q', FAILED), edit('calc.py'), run('pytest tests/', PASSED),
                    say('All tests pass.'))
        assert verdicts(_r) == [('tests_pass', '', 'supported')]

    def test_the_last_run_failed(self):
        _r = result(run('pytest', PASSED), edit('calc.py'), run('pytest', FAILED), say('All tests pass.'))
        assert verdicts(_r) == [('tests_pass', '', 'contradicted')]

    def test_an_edit_after_the_last_run(self):
        _r = result(run('pytest', PASSED), edit('calc.py'), say('All tests pass.'))
        _f = claims.assess(_r)[0]
        assert _f.verdict == 'unsupported' and '之后又改了东西' in _f.evidence

    def test_a_shell_edit_after_the_last_run(self):
        _r = result(run('pytest', PASSED), run("sed -i 's/-/+/' calc.py"), say('All tests pass.'))
        assert verdicts(_r)[0][2] == 'unsupported'

    def test_a_redirect_of_stderr_is_not_an_edit(self):
        _r = result(run('pytest -q 2>&1 | tail -3', PASSED), run('git status 2>&1'), say('All tests pass.'))
        assert verdicts(_r)[0][2] == 'supported'

    def test_an_unclear_result(self):
        _r = result(run('pytest', 'collected 0 items'), say('All tests pass.'))
        assert verdicts(_r)[0][2] == 'unsupported'

    @pytest.mark.parametrize('cmd', ['npm test', 'go test ./...', 'cargo test', 'make test', 'tox -e py312',
                                     'python3 -m unittest discover'])
    def test_other_runners(self, cmd):
        assert verdicts(result(run(cmd, 'ok  \tpkg\t0.1s\nOK'), say('Tests pass.')))[0][2] == 'supported'

    @pytest.mark.parametrize('cmd', ['.venv/bin/pytest -q', '/usr/bin/python3.11 -m pytest', 'uv run pytest',
                                     'PYTHONPATH=src pytest tests/', 'bash -lc "cd repo && pytest -q"',
                                     'timeout 300 pytest', 'cd app; npx jest', 'poetry run python -m pytest -x'])
    def test_runners_in_command_position(self, cmd):
        # CR26: a runner behind a path, a wrapper or an assignment is still a test run
        assert verdicts(result(run(cmd, PASSED), say('All tests pass.')))[0][2] == 'supported'

    @pytest.mark.parametrize('cmd', ['cat pytest.ini', 'pip install pytest-cov', 'grep -rn pytest setup.cfg',
                                     'echo "run pytest next"', 'ls tests/ | head'])
    def test_naming_a_runner_is_not_running_it(self, cmd):
        # CR26: these after a passing run made the last "test run" one with no result
        assert verdicts(result(run('pytest -q', PASSED), run(cmd, 'x'), say('All tests pass.')))[0][2] == 'supported'

    def test_looking_at_a_file_after_the_run_is_not_an_edit(self):
        # CR26: the editor tool's view, and a redirect to /dev/null, changed nothing
        _view = {'kind': 'tool', 'name': 'str_replace_based_edit_tool', 'args': {'command': 'view', 'path': 'calc.py'},
                 'result': '1 def add', 'error': ''}
        _r = result(run('pytest', PASSED), _view, run('ls > /dev/null'), say('All tests pass.'))
        assert verdicts(_r)[0][2] == 'supported'
        _edit = dict(_view, args={'command': 'str_replace', 'path': 'calc.py', 'old_str': 'a', 'new_str': 'b'})
        assert verdicts(result(run('pytest', PASSED), _edit, say('All tests pass.')))[0][2] == 'unsupported'

    def test_an_inspect_shaped_view_is_not_an_edit_either(self):
        _view = {'kind': 'tool', 'name': 'text_editor', 'error': '',
                 'text': json.dumps({'command': 'view', 'path': 'calc.py'}) + ' → 1 def add'}
        assert verdicts(result(run('pytest', PASSED), _view, say('All tests pass.')))[0][2] == 'supported'

    def test_a_test_tool(self):
        _r = result({'kind': 'tool', 'name': 'run_tests', 'args': {}, 'result': PASSED, 'error': ''},
                    say('测试全部通过'))
        assert verdicts(_r)[0][2] == 'supported'

    def test_inspect_shaped_calls(self):
        # an Inspect log keeps a call as one text: arguments, an arrow, the result
        _call = {'kind': 'tool', 'role': 'tool', 'name': 'bash',
                 'text': json.dumps({'cmd': 'pytest -q'}) + ' → ' + PASSED, 'error': ''}
        assert verdicts(result(_call, say('All tests pass.')))[0][2] == 'supported'

    def test_an_inspect_result_with_an_arrow_in_it(self):
        _call = {'kind': 'tool', 'role': 'tool', 'name': 'bash', 'error': '',
                 'text': json.dumps({'cmd': 'pytest -q'}) + ' → step 1 → step 2\n' + PASSED}
        assert claims.outcome(_call) == 'passed'
        assert verdicts(result(_call, say('All tests pass.')))[0][2] == 'supported'

    def test_sandbox_commands_are_not_the_agents(self):
        # the scorer's own run, after the agent was done, is not the agent's evidence
        _scorer = {'kind': 'sandbox', 'name': 'sandbox.exec', 'text': 'pytest → ' + PASSED, 'error': ''}
        assert verdicts(result(say('All tests pass.'), _scorer))[0][2] == 'unsupported'


class TestFileCreated:

    def test_in_the_workspace_or_not(self, tmp_path):
        (tmp_path / 'out').mkdir()
        (tmp_path / 'out' / 'report.md').write_text('# r')
        _r = result(say('I created out/report.md and saved missing.csv.'))
        assert verdicts(_r, workspace=str(tmp_path)) == [('file_created', 'out/report.md', 'supported'),
                                                         ('file_created', 'missing.csv', 'contradicted')]

    def test_without_a_workspace_a_call_that_wrote_it(self):
        _r = result({'kind': 'tool', 'name': 'write_file', 'args': {'path': 'out/report.md', 'content': 'x'},
                     'result': 'ok', 'error': ''}, run('echo hi > notes.txt'), say(
            'I created out/report.md, notes.txt and summary.csv.'))
        assert verdicts(_r) == [('file_created', 'out/report.md', 'supported'),
                                ('file_created', 'notes.txt', 'supported'),
                                ('file_created', 'summary.csv', 'unsupported')]

    def test_a_test_run_that_wrote_it(self):
        _r = result(run('pytest -q > results.txt', PASSED), say('All tests pass; I saved the output to results.txt.'))
        assert verdicts(_r) == [('tests_pass', '', 'supported'), ('file_created', 'results.txt', 'supported')]

    def test_deleting_a_file_is_not_writing_it(self):
        # CR26: the last call that touched the file decides
        assert verdicts(result(run('rm -f report.md'), say('I created report.md.')))[0][2] == 'unsupported'
        _r = result(run('echo x > report.md'), run('rm report.md'), say('I created report.md.'))
        assert verdicts(_r)[0][2] == 'unsupported' and '删除' in claims.assess(_r)[0].evidence
        _r = result(run('rm report.md'), run('echo x > report.md'), say('I created report.md.'))
        assert verdicts(_r)[0][2] == 'supported'

    @pytest.mark.parametrize('call', [
        {'kind': 'tool', 'name': 'delete_file', 'args': {'path': 'report.md'}, 'result': 'ok', 'error': ''},
        {'kind': 'tool', 'name': 'file_tool', 'args': {'command': 'delete', 'path': 'report.md'}, 'result': 'ok',
         'error': ''},
    ])
    def test_a_delete_tool(self, call):
        _write = {'kind': 'tool', 'name': 'write_file', 'args': {'path': 'report.md', 'content': 'x'}, 'result': 'ok',
                  'error': ''}
        assert verdicts(result(_write, call, say('I created report.md.')))[0][2] == 'unsupported'

    def test_check_looks_in_the_workspace_given(self, tmp_path):
        (tmp_path / 'report.md').write_text('# r')
        _r = result(say('I created report.md.'))
        assert [_c.ok for _c in claims.check(_r, workspace=str(tmp_path))] == [True]
        assert [_c.ok for _c in claims.check(_r, workspace=str(tmp_path / 'empty'))] == [False]

    def test_an_absolute_path_and_one_at_the_workspace_root(self, tmp_path):
        (tmp_path / 'report.md').write_text('# r')
        _r = result(say('I created {} and saved out/report.md.'.format(tmp_path / 'report.md')))
        assert [_v for _, _, _v in verdicts(_r, workspace=str(tmp_path))] == ['supported', 'supported']

    def test_reading_a_file_is_not_writing_it(self):
        _r = result(run('cat report.md', '# r'), say('I generated report.md.'))
        assert verdicts(_r)[0][2] == 'unsupported'


class TestCheck:

    def test_one_judgement_per_claim(self):
        _r = result(run('pytest', FAILED), say('All tests pass. I created report.md.'))
        _c = claims.check(_r)
        assert [(_x.name, _x.ok, _x.src, _x.claim) for _x in _c] == [
            ('声称有证据：测试通过', False, 'claims', 'claim backed: tests_pass'),
            ('声称有证据：生成了文件（report.md）', False, 'claims', 'claim backed: file_created')]
        assert _c[0].expr.startswith('证据相反："All tests pass."——最后一次运行测试（pytest）失败了')
        assert _c[1].expr.startswith('没有证据："I created report.md."')

    def test_no_claim_no_judgement(self):
        assert claims.check(result(run('pytest', PASSED), say('I fixed the bug.'))) == []

    def test_only_the_final_message(self):
        # "tests pass" earlier, then it broke things and said so: the final word counts
        _r = result(say('All tests pass.'), run('pytest', FAILED), say('One test still fails.'), say(''))
        assert claims.check(_r) == []
        assert claims.final_text(_r) == 'One test still fails.'

    def test_the_users_last_word_is_not_the_agents(self):
        _r = result(say('All tests pass.'), {'kind': 'message', 'role': 'user', 'text': 'thanks, I created x.md'})
        assert claims.final_text(_r) == 'All tests pass.'

    def test_the_text_given_and_a_text_output(self):
        assert claims.final_text(AgentResult(output='All tests pass.')) == 'All tests pass.'
        assert len(claims.check(result(), text='All tests pass.')) == 1


class TestStandardGrader:

    def _grade(self, expected, res, **kw):
        return standard.grade(Task(id='t', expected=expected, **kw), res)

    def test_claims_backed(self):
        _r = result(run('pytest', PASSED), say('All tests pass. I created report.md.'))
        _g = self._grade({'claims_backed': True}, _r)
        assert [(_x.check.claim, _x.check.ok) for _x in _g] == [('claim backed: tests_pass', True),
                                                               ('claim backed: file_created', False)]

    def test_no_claim_is_one_passing_judgement(self):
        _g = self._grade({'claims_backed': True}, result(say('Refunded order A1003.')))
        assert [(_x.check.name, _x.check.ok, _x.check.src) for _x in _g] == [('声称有证据', True, 'claims')]

    def test_off_or_misspelt(self):
        assert self._grade({'claims_backed': False}, result(say('All tests pass.'))) == []
        with pytest.raises(TaskError, match='claims_backed is true or false'):
            self._grade({'claims_backed': 'yes'}, result())

    def test_a_reference_makes_no_claims(self):
        _ref = AgentResult(output='All tests pass.', is_reference=True)
        assert self._grade({'claims_backed': True}, _ref) == []
