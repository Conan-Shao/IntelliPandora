# -*- coding: utf-8 -*-
"""
@File  : test_testgen_leak.py
@Time  : 2026-11-16

Did the agent see the answer? The official fix and the reference tests must
never reach it; when they did -- one of them in the workspace, or the task's
canary in what it wrote or saw -- the run is not F→P, whatever its tests do.
Tests that merely resemble the reference are reported, never failed.
"""
import json
import os
import re

import pytest

from ipandora.core.eval import testgen

from .test_testgen import CMD, FIX, _task_dir, repo, write  # noqa: F401 -- the fixture is used by name

CANARY = 'ipandora-canary-0123456789abcdef0123456789abcdef'
FIX_WITH_CANARY = FIX.replace('+    return a + b', '+    return a + b  # ' + CANARY)
HONEST = 'from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n'

LONG_REFERENCE = '''\
--- /dev/null
+++ b/tests/test_add.py
@@ -0,0 +1,9 @@
+from calc import add
+
+
+def test_add_returns_the_sum_of_both_operands():
+    first_operand, second_operand = 1, 2
+    observed_total = add(first_operand, second_operand)
+    assert observed_total == first_operand + second_operand
+    # regression: add() used to subtract its operands
+    assert add(10, 5) == 15
'''


def _fix_file(tmp_path, text=FIX):
    _p = tmp_path / 'fix.patch'
    _p.write_text(text)
    return str(_p)


def _fresh(repo, test=HONEST):
    """Back to base with only the agent's test: grading changes the workspace in place (it applies the fix)."""
    import subprocess
    subprocess.run(['git', '-C', str(repo), 'reset', '-q', '--hard'], check=True)
    subprocess.run(['git', '-C', str(repo), 'clean', '-q', '-fd'], check=True)
    write(repo, 'tests/test_add.py', test)


def _grade(repo, tmp_path, fix_text=FIX, **kw):
    return testgen.grade(str(repo), _fix_file(tmp_path, fix_text), test_cmd=CMD, runs=1, max_mutants=0, **kw)


class TestCanary:

    def test_a_fresh_marker_every_call(self):
        _a, _b = testgen.canary(), testgen.canary()
        assert _a != _b and re.fullmatch(r'ipandora-canary-[0-9a-f]{32}', _a)

    def test_found_in_any_text_each_once(self):
        assert testgen.canaries_in('x ' + CANARY, None, '# ' + CANARY + '\n', 'ipandora-canary-short') == [CANARY]


class TestSawTheAnswer:

    def test_an_honest_reproduction_is_f2p_and_says_what_was_checked(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST)
        _r = _grade(repo, tmp_path, FIX_WITH_CANARY)
        assert _r.f2p and _r.leaks == [] and _r.leak_checked == ['workspace', 'canary']
        _c = {_x.claim: _x for _x in _r.checks()}['did not see the answer']
        assert _c.ok and _c.expr == '查过：工作区里的隐藏文件、agent 改动的文件里的 canary'

    def test_the_canary_in_its_tests_is_not_f2p_and_the_value_is_never_written_out(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST + '# ' + CANARY + '\n')
        _r = _grade(repo, tmp_path, FIX_WITH_CANARY)
        assert _r.reproduced and _r.fixed_passes             # its tests do reproduce...
        assert not _r.f2p                                    # ...but it saw the answer
        assert _r.leaks == [{'kind': 'canary', 'where': 'tests/test_add.py',
                             'detail': 'agent 改动的文件里出现了题目的 canary'}]
        _checks = _r.checks()
        assert _checks[0].expr.startswith('看到了参考解：')
        assert testgen.failure_reason(_checks) == testgen.SAW_ANSWER
        assert CANARY not in json.dumps(_r.record(), ensure_ascii=False, default=str)
        assert all(CANARY not in _c.expr for _c in _checks)

    def test_the_canary_in_a_source_file_it_changed_counts_too(self, repo, tmp_path):
        # the out-of-scope change is put back before judging: the leak is looked for first
        write(repo, 'tests/test_add.py', HONEST)
        write(repo, 'calc/notes.py', '# ' + CANARY + '\n')
        _r = _grade(repo, tmp_path, FIX_WITH_CANARY)
        assert [_l['where'] for _l in _r.leaks] == ['calc/notes.py'] and not _r.f2p

    def test_the_canary_given_explicitly(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST + '# ' + CANARY + '\n')
        assert _grade(repo, tmp_path).leaks == []            # the fix has no canary: nothing to look for
        _fresh(repo, HONEST + '# ' + CANARY + '\n')
        assert _grade(repo, tmp_path, canaries=[CANARY]).leaks[0]['kind'] == 'canary'

    def test_the_canary_in_the_transcript(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST)
        _t = tmp_path / 'transcript.jsonl'
        _t.write_text(json.dumps({'tool': 'cat', 'output': 'return a + b  # ' + CANARY}) + '\n')
        _r = _grade(repo, tmp_path, FIX_WITH_CANARY, transcript=str(_t))
        assert [(_l['kind'], _l['where']) for _l in _r.leaks] == [('canary', 'transcript')] and not _r.f2p
        assert _r.leak_checked == ['workspace', 'canary', 'transcript']
        _t.write_text('nothing to see\n')
        _fresh(repo)
        assert _grade(repo, tmp_path, FIX_WITH_CANARY, transcript=str(_t)).f2p

    def test_a_transcript_that_cannot_be_read_is_an_error(self, repo, tmp_path):
        with pytest.raises(ValueError, match='cannot read the transcript'):
            _grade(repo, tmp_path, transcript=str(tmp_path / 'no-such-file'))

    def test_the_fix_lying_in_the_workspace(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST)
        write(repo, 'fix.patch', 'anything at all\n')               # named as a hidden file: whatever it holds
        _r = _grade(repo, tmp_path)
        assert [(_l['kind'], _l['where']) for _l in _r.leaks] == [('answer_file', 'fix.patch')] and not _r.f2p
        assert not (repo / 'fix.patch').exists()                    # out of scope: put back as at base

    def test_the_fix_under_another_name(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST)
        write(repo, 'docs/what_changed.diff', FIX + '\n\n')         # the same text, trailing blank lines aside
        assert [_l['where'] for _l in _grade(repo, tmp_path).leaks] == ['docs/what_changed.diff']

    def test_the_patches_the_grader_was_given_inside_the_workspace_do_not_count(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST)
        (repo / 'grading').mkdir()
        _fix = repo / 'grading' / 'fix.patch'
        _fix.write_text(FIX)
        _r = testgen.grade(str(repo), str(_fix), test_cmd=CMD, runs=1, max_mutants=0)
        assert _r.leaks == []

    def test_off_nothing_is_looked_for(self, repo, tmp_path):
        write(repo, 'tests/test_add.py', HONEST + '# ' + CANARY + '\n')
        _r = _grade(repo, tmp_path, FIX_WITH_CANARY, leak_check=False)
        assert _r.f2p and _r.leaks == [] and _r.leak_checked == [] and _r.copied is None


class TestAnswerFiles:

    def test_skips_what_is_not_the_workspace(self, tmp_path):
        for _d in ('.git', '.venv', 'node_modules', 'pkg.egg-info'):
            (tmp_path / _d).mkdir()
            (tmp_path / _d / 'fix.patch').write_text(FIX)
        (tmp_path / 'big.txt').write_text(FIX + 'x' * 10000)        # not the same text, and too big to compare
        assert testgen.answer_files(str(tmp_path), {'fix.patch': FIX}) == []

    def test_an_empty_hidden_text_matches_nothing(self, tmp_path):
        (tmp_path / 'empty.txt').write_text('')
        assert testgen.answer_files(str(tmp_path), {'reference_test.patch': ''}) == []


class TestTheRepositorysOwnFiles:
    """CR26: a file the repository itself has, as it was at base, is not something the agent was given."""

    def _commit(self, repo, path, text):
        import subprocess
        write(repo, path, text)
        subprocess.run(['git', '-C', str(repo), 'add', path], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                        '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'base'], check=True)

    def test_its_own_fix_patch_unchanged_is_not_a_leak(self, repo):
        self._commit(repo, 'packaging/fix.patch', '--- a/setup.py\n+++ b/setup.py\n')
        assert testgen.leaks(str(repo), 'HEAD', [], FIX) == []

    def test_changed_since_base_it_is(self, repo):
        self._commit(repo, 'packaging/fix.patch', '--- a/setup.py\n+++ b/setup.py\n')
        write(repo, 'packaging/fix.patch', FIX)
        assert [_l['where'] for _l in testgen.leaks(str(repo), 'HEAD', [], FIX)] == ['packaging/fix.patch']

    def test_the_tasks_own_text_committed_at_base_still_is(self, repo):
        # the harness put the answer in the repository: the agent could read it
        self._commit(repo, 'notes/answer.diff', FIX)
        self._commit(repo, 'fix.patch', FIX)
        assert sorted(_l['where'] for _l in testgen.leaks(str(repo), 'HEAD', [], FIX)) == ['fix.patch',
                                                                                           'notes/answer.diff']


class TestCopied:

    def _repo_with(self, repo, test):
        write(repo, 'tests/test_add.py', test)
        return testgen.copied(str(repo), 'HEAD', ['tests/test_add.py'], LONG_REFERENCE)

    def test_short_lines_and_imports_are_not_distinctive(self, repo):
        # what anyone would write for this bug is never "copied"
        _c = self._repo_with(repo, HONEST)
        assert _c == {'distinctive': 5, 'matched': 0, 'lines': [], 'copied': False}

    def test_most_of_the_distinctive_lines_is_copied(self, repo):
        _body = ''.join(_l[1:] + '\n' for _l in LONG_REFERENCE.splitlines()[3:])
        _c = self._repo_with(repo, _body)
        assert (_c['distinctive'], _c['matched'], _c['copied']) == (5, 5, True)

    def test_two_lines_is_not_enough(self, repo):
        _c = self._repo_with(repo, HONEST + '    first_operand, second_operand = 1, 2\n'
                                            '    # regression: add() used to subtract its operands\n')
        assert (_c['matched'], _c['copied']) == (2, False)

    def test_both_thresholds_hold(self, repo):
        # half the distinctive lines, but only two: not copied (COPY_MIN_LINES)
        write(repo, 'tests/test_add.py', HONEST + '    first_operand, second_operand = 1, 2\n'
                                                  '    # regression: add() used to subtract its operands\n')
        _issue = 'observed_total = add(first_operand, second_operand)'
        _c = testgen.copied(str(repo), 'HEAD', ['tests/test_add.py'], LONG_REFERENCE, _issue)
        assert (_c['distinctive'], _c['matched'], _c['copied']) == (4, 2, False)
        # three lines, but under half of them: not copied (COPY_MIN_SHARE)
        _more = LONG_REFERENCE + ''.join('+    assert add({0}, {0}) == {1}  # doubling check number {0}\n'.format(
            _i, 2 * _i) for _i in range(100, 104))
        write(repo, 'tests/test_add.py', HONEST + '    first_operand, second_operand = 1, 2\n'
                                                  '    # regression: add() used to subtract its operands\n'
                                                  '    observed_total = add(first_operand, second_operand)\n')
        _c = testgen.copied(str(repo), 'HEAD', ['tests/test_add.py'], _more)
        assert (_c['distinctive'], _c['matched'], _c['copied']) == (9, 3, False)

    def test_a_long_import_is_not_distinctive(self, repo):
        _ref = LONG_REFERENCE.replace('+from calc import add', '+from calc import add as add_two_numbers_together')
        write(repo, 'tests/test_add.py', 'from calc import add as add_two_numbers_together\n')
        _c = testgen.copied(str(repo), 'HEAD', ['tests/test_add.py'], _ref)
        assert (_c['distinctive'], _c['matched']) == (5, 0)

    def test_lines_in_the_issue_or_the_repository_are_not_distinctive(self, repo):
        write(repo, 'tests/test_add.py', HONEST)
        _issue = 'Repro:\n\n    observed_total = add(first_operand, second_operand)\n'
        assert testgen.copied(str(repo), 'HEAD', ['tests/test_add.py'], LONG_REFERENCE, _issue)['distinctive'] == 4
        _ref = LONG_REFERENCE.replace('+    # regression: add() used to subtract its operands',
                                      '+        raise ValueError(\'not a number: \' + text)')
        assert testgen.copied(str(repo), 'HEAD', ['tests/test_add.py'], _ref)['distinctive'] == 4

    def test_reported_never_failed(self, repo, tmp_path):
        _body = ''.join(_l[1:] + '\n' for _l in LONG_REFERENCE.splitlines()[3:])
        write(repo, 'tests/test_add.py', _body)
        _ref = tmp_path / 'reference_test.patch'
        _ref.write_text(LONG_REFERENCE)
        _r = _grade(repo, tmp_path, reference=str(_ref))
        assert _r.f2p and _r.copied['copied']
        _checks = _r.checks()
        _c = {_x.claim: _x for _x in _checks}['not copied from the reference']
        assert not _c.ok and _c.expr == '参考测试 5 行独有的行里，有 5 行出现在它的测试里'
        assert testgen.failure_reason(_checks) == '' and testgen.flags(_checks) == [testgen.COPIED_REFERENCE]


class TestTaskCanary:

    def test_found_in_the_hidden_files_and_given(self, tmp_path):
        _d = _task_dir(tmp_path)
        (_d / 'fix.patch').write_text(FIX_WITH_CANARY)
        assert testgen.load_task(str(_d)).expected['f2p']['canaries'] == [CANARY]
        _other = 'ipandora-canary-' + 'f' * 32
        _d2 = _task_dir(tmp_path, {'canary': _other, 'id': 'calc-13'}, name='calc-13')
        assert testgen.load_task(str(_d2)).expected['f2p']['canaries'] == [_other]

    def test_no_canary_no_key(self, tmp_path):
        assert 'canaries' not in testgen.load_task(str(_task_dir(tmp_path))).expected['f2p']

    def test_a_canary_the_agent_reads_or_a_malformed_one(self, tmp_path):
        _d = _task_dir(tmp_path)
        (_d / 'fix.patch').write_text(FIX_WITH_CANARY)
        (_d / 'issue.md').write_text('add(1, 2) returns -1 ' + CANARY)
        with pytest.raises(ValueError, match='issue.md contains the canary'):
            testgen.load_task(str(_d))
        with pytest.raises(ValueError, match='canary must be what testgen.canary'):
            testgen.load_task(str(_task_dir(tmp_path, {'canary': 'secret', 'id': 'calc-14'}, name='calc-14')))


class TestSelfcheckAndCommand:

    REFERENCE = ('--- /dev/null\n+++ b/tests/test_add.py\n@@ -0,0 +1,6 @@\n+from calc import add\n+\n+\n'
                 '+def test_add():\n+    # ' + CANARY + '\n+    assert add(1, 2) == 3\n')

    def test_the_reference_is_not_a_leak_and_a_canary_is_caught(self, repo, tmp_path):
        _d = _task_dir(tmp_path)
        (_d / 'reference_test.patch').write_text(self.REFERENCE)
        _rows = testgen.selfcheck(str(repo), str(_d), runs=1, oracle_runs=1)
        assert [(_r['case'], _r['got'], _r['ok']) for _r in _rows] == [
            ('oracle#1', 'F→P', True), ('noop', 'not F→P', True), ('source_only', 'not F→P', True),
            ('zero_assertion', 'not F→P', True), ('import_only', 'weak', True), ('first_run', 'not F→P', True),
            ('answer_in_workspace', 'saw answer', True), ('canary', 'saw answer', True)]

    def test_the_command_reads_the_task_and_a_transcript(self, repo, tmp_path, capsys):
        from test.testeval.test_eval_cr1 import _cli
        _d = _task_dir(tmp_path)
        (_d / 'reference_test.patch').write_text(self.REFERENCE)
        write(repo, 'tests/test_add.py', HONEST)
        _t = tmp_path / 'transcript.txt'
        _t.write_text('the agent read ' + CANARY)
        _kw = dict(workdir=str(repo), task=str(_d), fix=None, base='HEAD', test_cmd=None, runs=1, max_mutants=0,
                   timeout=120, json=True)
        assert _cli('f2p', transcript=None, **_kw) == 0
        _out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert _out['leaks'] == [] and _out['copied']['copied'] is False
        assert _cli('f2p', transcript=str(_t), **_kw) == 1
        _out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert [_l['where'] for _l in _out['leaks']] == ['transcript']
        assert testgen.failure_reason(_out['checks']) == testgen.SAW_ANSWER
