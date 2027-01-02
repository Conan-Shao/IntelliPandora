# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_run_command.py
@Time  : 2026-08-02

`ipandora run` is the only way most people will ever produce a report, so it is
worth testing as a command rather than as the library underneath it.

Driven as a subprocess: the command calls sys.exit, and its exit code is the
part CI depends on.
"""
import json
import os
import re
import subprocess
import sys
import textwrap

import pytest

PASSING = '''
    def test_ok():
        assert True
'''

FAILING = '''
    from ipandora.core.assertion import assert_all, failed, gap, passed

    def test_ok():
        """一条通过的用例"""
        assert_all(passed('状态正确', 'status = 200', src='api'),
                   gap('订单实际落库', '只查了接口返回，未查数据库', src='derived'))

    def test_broken():
        """一条失败的用例"""
        assert_all(failed('金额一致', 'got 3, want 5', src='api'))
'''


def write_suite(tmp_path, name, body):
    _file = tmp_path / name
    _file.write_text(textwrap.dedent(body), encoding='utf-8')
    return str(_file)


def ipandora(*args, reports=None, cwd=None):
    _env = dict(os.environ)
    if reports:
        _env['IPANDORA_REPORTS_DIR'] = str(reports)
    return subprocess.run(
        [sys.executable, '-m', 'ipandora.run'] + list(args),
        capture_output=True, text=True, env=_env, cwd=cwd, timeout=180)


@pytest.fixture
def reports(tmp_path):
    return tmp_path / 'reports'


class TestOneCommandProducesAReport:
    def test_a_passing_run_exits_zero_and_writes_html(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_p.py', PASSING)
        done = ipandora('run', suite, reports=reports)
        assert done.returncode == 0, done.stderr
        assert (reports / 'index.html').is_file()
        runs = [p for p in reports.iterdir() if p.is_dir()]
        assert len(runs) == 1
        assert (runs[0] / 'report.html').is_file()
        assert (runs[0] / 'report.json').is_file()

    def test_a_failing_run_exits_nonzero(self, tmp_path, reports):
        """CI goes green on red otherwise -- the verdict is the run's, not the
        report's."""
        suite = write_suite(tmp_path, 'test_f.py', FAILING)
        assert ipandora('run', suite, reports=reports).returncode == 1

    def test_the_report_path_is_printed(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_p.py', PASSING)
        out = ipandora('run', suite, reports=reports).stdout
        assert 'report.html' in out and 'index.html' in out

    def test_the_summary_names_checks_and_gaps(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_f.py', FAILING)
        out = ipandora('run', suite, reports=reports).stdout
        assert '未覆盖' in out and '通过率' in out

    def test_the_html_carries_the_structured_evidence(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_f.py', FAILING)
        ipandora('run', suite, reports=reports)
        run_dir = next(p for p in reports.iterdir() if p.is_dir())
        html = (run_dir / 'report.html').read_text(encoding='utf-8')
        # the check names, not just a pytest traceback
        assert '金额一致' in html and 'got 3, want 5' in html
        assert '订单实际落库' in html

    def test_the_json_is_machine_readable(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_f.py', FAILING)
        ipandora('run', suite, reports=reports)
        run_dir = next(p for p in reports.iterdir() if p.is_dir())
        data = json.loads((run_dir / 'report.json').read_text(encoding='utf-8'))
        assert data['totals']['failed'] == 1
        assert data['check_totals']['gap'] == 1


class TestHistoryAccumulates:
    def test_two_runs_leave_two_reports(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_p.py', PASSING)
        ipandora('run', suite, reports=reports)
        ipandora('run', suite, reports=reports)
        assert len([p for p in reports.iterdir() if p.is_dir()]) == 2
        assert len(json.loads((reports / 'index.json').read_text(encoding='utf-8'))) == 2

    def test_the_index_shows_what_regressed(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_same.py', PASSING)
        assert ipandora('run', suite, reports=reports).returncode == 0

        # same file, one case now broken -- this is the question a CI report
        # gets opened to answer
        write_suite(tmp_path, 'test_same.py', '''
            def test_ok():
                assert True

            def test_ok2():
                assert 0
        ''')
        assert ipandora('run', suite, reports=reports).returncode == 1

        newest = json.loads((reports / 'index.json').read_text(encoding='utf-8'))[0]
        # endswith, not equality: a pytest nodeid is relative to the rootdir it
        # resolved, so the same run invoked from a different directory records
        # the same case under a longer path. Pinning the exact string ties this
        # case to where the suite happens to be run from -- the same
        # nodeid-is-not-stable trap that once made the evidence recorder
        # collide two runs of the same file.
        assert len(newest['new_failures']) == 1
        assert newest['new_failures'][0].endswith('test_same.py::test_ok2')


class TestFlags:
    def test_no_report_writes_nothing(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_p.py', PASSING)
        done = ipandora('run', suite, '--no-report', reports=reports)
        assert done.returncode == 0
        assert not (reports / 'index.html').exists()

    def test_a_selector_that_matches_nothing_is_a_failure(self, tmp_path, reports):
        # the classic silent pass: a typo'd selector used to look like success
        assert ipandora('run', 'no_such_test_xyz', reports=reports).returncode == 1

    def test_report_dir_without_archiving_writes_in_place(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_p.py', PASSING)
        flat = tmp_path / 'flat'
        done = ipandora('run', suite, '-d', str(flat), '--no-archive', reports=reports)
        assert done.returncode == 0
        assert (flat / 'report.html').is_file()
        assert not (flat / 'index.json').exists()


class TestJudgementBaselineGate:
    """--update-baseline and --fail-on-weakened, as CI would run them."""

    STRONG = '''
        def test_fee():
            fee = 50
            assert fee <= 100
            assert fee >= 0
    '''
    WEAK = '''
        def test_fee():
            fee = 50
            assert fee <= 1000
    '''

    def project(self, tmp_path):
        (tmp_path / 'tests').mkdir()
        (tmp_path / 'tests' / 'test_fee.py').write_text(
            textwrap.dedent(self.STRONG), encoding='utf-8')
        return tmp_path

    def cli(self, root, *args):
        _env = dict(os.environ)
        _env.update({'IPANDORA_REPORTS_DIR': str(root / 'reports'),
                     'IPANDORA_RUNS_DIR': str(root / 'runs')})
        _env.pop('IPANDORA_CONFIG_DIR', None)
        return subprocess.run([sys.executable, '-m', 'ipandora.run', 'run', 'tests'] + list(args),
                              capture_output=True, text=True, env=_env, cwd=str(root), timeout=180)

    def test_the_whole_loop(self, tmp_path):
        root = self.project(tmp_path)
        made = self.cli(root, '--update-baseline', '--no-report')
        assert made.returncode == 0, made.stdout + made.stderr
        baseline = json.loads((root / 'conf' / 'judgements.json').read_text(encoding='utf-8'))
        assert baseline['cases']['tests/test_fee.py::test_fee']['claims'] == [
            'assert fee <= 100', 'assert fee >= 0']

        (root / 'tests' / 'test_fee.py').write_text(textwrap.dedent(self.WEAK), encoding='utf-8')

        lenient = self.cli(root, '--no-report')
        assert lenient.returncode == 0                       # reported, not gated
        assert '放宽' in lenient.stdout and '删除' in lenient.stdout

        gated = self.cli(root, '--no-report', '--fail-on-weakened')
        assert gated.returncode == 1
        assert '--fail-on-weakened' in gated.stdout

        accepted = self.cli(root, '--no-report', '--fail-on-weakened', '--update-baseline')
        assert accepted.returncode == 0
        again = self.cli(root, '--no-report', '--fail-on-weakened')
        assert again.returncode == 0 and '判定变化' not in again.stdout

    def test_no_baseline_flag(self, tmp_path):
        root = self.project(tmp_path)
        self.cli(root, '--update-baseline', '--no-report')
        (root / 'tests' / 'test_fee.py').write_text(textwrap.dedent(self.WEAK), encoding='utf-8')
        assert self.cli(root, '--no-report', '--fail-on-weakened', '--no-baseline').returncode == 0


class TestTheTerminalSaysWhyEachFailed:
    """
    CR40: the terminal said "2 failed" and a path; why each failed was only in report.json. An agent
    without MCP reads the terminal, so each failure is listed there under what triage blamed.
    """

    MANY = '''
        import pytest

        from ipandora.core.assertion import assert_all, failed, gap, passed

        def test_ok():
            assert_all(passed('状态正确', 'status = 200', src='api'))

        def test_judges_nothing():
            pass

        def test_two_wrong():
            assert_all(gap('订单落库', '没查数据库', src='derived'),
                       failed('金额一致', 'got 3, want 5', src='api'), failed('币种一致', 'got USD', src='api'))

        def test_raises():
            raise RuntimeError('the fixture data is gone\\nand this is the second line')

        @pytest.mark.parametrize('n', range(7))
        def test_many(n):
            assert_all(failed('长度一致', 'x' * 300, src='api'))
    '''

    @staticmethod
    def block(out):
        """The failure lines: category headings, the cases under them, the closing hint."""
        _lines = out.splitlines()
        _start = next(_i for _i, _l in enumerate(_lines) if _l.startswith('  判定 '))
        _block = []
        for _line in [_l for _l in _lines[_start + 1:] if _l.strip()]:
            if not (re.match(r'  \S+（\d+）：', _line) or _line.startswith('    ') or _line.startswith('  从没通过过')):
                break
            _block.append(_line)
        return _block

    def test_each_failure_with_its_reason_and_the_judgement_that_did_not_hold(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_f.py', FAILING)
        block = self.block(ipandora('run', suite, '--no-report', reports=reports, cwd=str(tmp_path)).stdout)
        assert block == [
            '  产品缺陷（1）：对照需求核对实际值，确认后提缺陷',
            '    test_f.py::test_broken  高置信 · api 上的判定不成立：被测系统返回的值与判定不符',
            '      │ 金额一致：got 3, want 5',
        ]

    def test_a_passing_run_lists_nothing(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_p.py', PASSING)
        out = ipandora('run', suite, '--no-report', reports=reports, cwd=str(tmp_path)).stdout
        from ipandora.core.triage.category import LABEL
        assert 'PASS' in out and not any('  {}（'.format(_label) in out for _label in LABEL.values())

    def test_five_per_category_long_lines_clipped_errors_by_their_first_line(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_m.py', self.MANY)
        done = ipandora('run', suite, reports=reports, cwd=str(tmp_path))
        block = self.block(done.stdout)
        assert block[0].startswith('  产品缺陷（8）：')
        listed = [_l for _l in block if _l.startswith('    test_m.py::')]
        assert [_l.split()[0] for _l in listed if 'test_many' in _l or 'test_two' in _l] == [
            'test_m.py::test_two_wrong', 'test_m.py::test_many[0]', 'test_m.py::test_many[1]',
            'test_m.py::test_many[2]', 'test_m.py::test_many[3]']
        assert '      │ 金额一致：got 3, want 5（另有 1 条不成立）' in block
        assert '      │ 长度一致：' + 'x' * 155 + '…' in block           # 160 characters, then clipped
        assert '    … 共 8 条，其余在报告里' in block
        raised = block.index(next(_l for _l in block if _l.startswith('    test_m.py::test_raises')))
        assert block[raised + 1] == '      │ RuntimeError: the fixture data is gone'
        assert 'report.html' in done.stdout
        # a pass that judged nothing is said elsewhere in the summary, not here as a failure
        assert '1 unverified' in done.stdout and not any('test_judges_nothing' in _l for _l in block)

    def test_without_a_report_it_does_not_point_to_one(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_m.py', self.MANY)
        block = self.block(ipandora('run', suite, '--no-report', reports=reports, cwd=str(tmp_path)).stdout)
        assert '    … 共 8 条' in block

    def test_a_case_the_baseline_never_saw_pass_is_marked(self, tmp_path):
        (tmp_path / 'conf').mkdir()
        (tmp_path / 'tests').mkdir()
        (tmp_path / 'tests' / 'test_fee.py').write_text(textwrap.dedent('''
            def test_old():
                fee = 1
                assert fee >= 0
        '''), encoding='utf-8')
        _env = dict(os.environ, IPANDORA_REPORTS_DIR=str(tmp_path / 'reports'),
                    IPANDORA_RUNS_DIR=str(tmp_path / 'runs'))
        _env.pop('IPANDORA_CONFIG_DIR', None)

        def cli(*args):
            return subprocess.run([sys.executable, '-m', 'ipandora.run', 'run', 'tests', '--no-report'] + list(args),
                                  capture_output=True, text=True, env=_env, cwd=str(tmp_path), timeout=180)
        assert cli('--update-baseline').returncode == 0
        (tmp_path / 'tests' / 'test_fee.py').write_text(textwrap.dedent('''
            def test_old():
                fee = -1
                assert fee >= 0

            def test_new():
                fee = 50
                assert fee == 0
        '''), encoding='utf-8')
        block = self.block(cli().stdout)
        assert [_l.split()[0] for _l in block if _l.startswith('    tests/')] == [
            'tests/test_fee.py::test_old', 'tests/test_fee.py::test_new（从没通过过）']
        assert block[-1] == '  从没通过过的用例，期望值也可能写错了：对照需求核对，不是对照这次的返回值'

    def test_what_it_prints_is_redacted(self, tmp_path, reports):
        # CR42: these lines land in CI logs; they come from the report, which is redacted
        suite = write_suite(tmp_path, 'test_t.py', '''
            from ipandora.core.assertion import assert_all, failed

            def test_token():
                assert_all(failed('鉴权头', 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop', src='api'))
        ''')
        out = ipandora('run', suite, '--no-report', reports=reports, cwd=str(tmp_path)).stdout
        # pytest's own traceback above it quotes the test's source; that is pytest's, not ours
        assert '      │ 鉴权头：Authorization: ***REDACTED***' in self.block(out)
        assert not any('eyJhbGci' in _l for _l in self.block(out))

    def test_no_hint_when_every_failure_passed_before(self, tmp_path, reports):
        suite = write_suite(tmp_path, 'test_f.py', FAILING)
        block = self.block(ipandora('run', suite, '--no-report', reports=reports, cwd=str(tmp_path)).stdout)
        assert not any('从没通过过' in _l for _l in block)
