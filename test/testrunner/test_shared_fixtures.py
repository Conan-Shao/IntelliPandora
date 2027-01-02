# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_shared_fixtures.py
@Time  : 2026-12-27

What a session's or a module's fixture judges, a failure written down as expected, and running
several targets: found testing a real service with the framework (docs/design/decisions/36 §A2).
"""
import textwrap

import pytest

from ipandora.core.report import build_from_run
from ipandora.core.report.junit import to_junit
from ipandora.core.runner import inventory, run
from ipandora.core.runner.result import CaseResult, RunResult

SUITE = '''
    import pytest
    from ipandora.core.assertion import assert_all, require, that

    @pytest.fixture(scope='session')
    def service():
        require(that(200, 'service') == 200)
        yield
        assert_all(that('gone', 'after') == 'gone')

    @pytest.fixture(scope='module')
    def users(service):
        assert_all(that(3, 'users') == {users})

    @pytest.fixture
    def order():
        require(that('PAID', 'order') == 'PAID')

    def test_first(users, order):
        assert_all(that(1, 'a') == 1)

    def test_second(users):
        assert_all(that(2, 'b') == 2)
'''


@pytest.fixture(autouse=True)
def no_project_baseline(monkeypatch, tmp_path):
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))


def suite(tmp_path, body, name='test_shared.py'):
    (tmp_path / 'pytest.ini').write_text('[pytest]\n', encoding='utf-8')         # names are relative to it
    _file = tmp_path / name
    _file.write_text(textwrap.dedent(body), encoding='utf-8')
    return str(_file)


def quiet(target, **kw):
    return run(target, persist=False, quiet=True, baseline='', **kw)


class TestWhatASharedFixtureJudges:

    def test_it_is_the_fixtures_and_not_the_first_cases(self, tmp_path):
        _run = quiet(suite(tmp_path, SUITE.replace('{users}', '3')))
        _first, _second = _run.cases
        assert [(_c['claim'], _c.get('fixture', '')) for _c in _first.checks] == [
            ('service == 200', 'test_shared.py::service'), ('users == 3', 'test_shared.py::users'),
            ("order == 'PAID'", ''), ('a == 1', '')]
        # torn down inside the last case, and still the fixture's
        assert [(_c['claim'], _c.get('fixture', '')) for _c in _second.checks] == [
            ('b == 2', ''), ("after == 'gone'", 'test_shared.py::service')]
        _built = inventory.build(_run)
        assert [_e['claims'] for _e in _built['cases'].values()] == [['a == 1', "order == 'PAID'"], ['b == 2']]
        assert _built['fixtures'] == {'test_shared.py::service': ["after == 'gone'", 'service == 200'],
                                      'test_shared.py::users': ['users == 3']}

    def test_the_other_case_first_is_the_same_inventory(self, tmp_path):
        _body = SUITE.replace('{users}', '3')
        _file = suite(tmp_path, _body)
        _base = inventory.build(quiet(_file))
        _alone = quiet(_file + '::test_second')
        assert [_f.to_dict() for _f in inventory.compare(_base, _alone)] == []

    def test_one_that_fails_leaves_nothing_open(self, tmp_path):
        # its setup raised: what the next cases judge is their own, and what it did not reach is not removed
        _run = quiet(suite(tmp_path, SUITE.replace('{users}', '4') + '''
    def test_alone():
        assert_all(that(5, 'c') == 5)
'''))
        _by = {_c.name: _c for _c in _run.cases}
        assert [_c.outcome for _c in _run.cases] == ['error', 'error', 'passed']
        assert [(_c['claim'], _c.get('fixture', '')) for _c in _by['test_alone'].checks][0] == ('c == 5', '')
        assert 'test_shared.py::users' not in inventory.build(_run).get('fixtures', {})

    @pytest.mark.parametrize('workers', [None, 2])
    def test_one_it_dropped_fails_it_for_every_case(self, tmp_path, workers):
        # only the first case to ask failed: one in a serial run, one for each worker in a parallel one (CR93)
        if workers:
            pytest.importorskip('xdist')
        _run = quiet(suite(tmp_path, '''
            import pytest
            from ipandora.core.assertion import assert_all, that

            @pytest.fixture(scope='session')
            def service():
                that('down', 'state') == 'up'

            @pytest.fixture(scope='module')
            def kept():
                return that(1, 'later') == 2

            @pytest.mark.parametrize('n', range(4))
            def test_uses(service, n):
                assert_all(that(n, 'n') < 4)

            def test_alone(kept):
                assert_all(that(1, 'a') == 1)
        '''), workers=workers)
        assert [_c.outcome for _c in _run.cases] == ['error'] * 4 + ['passed']
        assert {_c.message.splitlines()[0] for _c in _run.cases[:4]} == {'Judgement made and never asserted (1)'}
        assert {_c.get('fixture') for _case in _run.cases[:4] for _c in _case.checks} == {'test_shared.py::service'}

    def test_the_report_counts_neither_and_shows_whose_it_is(self, tmp_path):
        from ipandora.core.report.render import to_html
        _report = build_from_run(quiet(suite(tmp_path, SUITE.replace('{users}', '3'))))
        assert _report.check_totals == {'passed': 3, 'failed': 0, 'gap': 0}
        assert '夹具 test_shared.py::users' in to_html(_report)


def shared(name, *claims, ok=True):
    return [{'name': _c, 'claim': _c, 'ok': ok, 'kind': 'assert', 'fixture': name} for _c in claims]


def result(checks, nodeid='t.py::a', selector='tests'):
    return RunResult(run_id='r', selector=selector, cases=[CaseResult(nodeid, 'passed', checks=checks)])


OWN = [{'name': 'a == 1', 'claim': 'a == 1', 'ok': True, 'kind': 'assert'}]


class TestTheBaselineKeepsThem:

    def test_one_made_weaker_is_found(self):
        _base = inventory.build(result(OWN + shared('env', 'users >= 3', 'up == 1')))
        (_loose, _gone) = inventory.compare(_base, result(OWN + shared('env', 'users >= 1')))
        assert (_loose.kind, _loose.line()) == ('loosened', '~ 放宽  夹具 env  users >= 3 → users >= 1')
        assert (_gone.kind, _gone.line(), _gone.weakening) == ('removed', '- 删除  夹具 env  up == 1', True)

    def test_all_of_them_removed_is_found(self):
        # the fixture is then in no evidence, and nothing was said (CR93)
        _base = inventory.build(result(OWN + shared('env', 'users == 3', 'up == 1')))
        assert [(_f.kind, _f.nodeid, _f.before) for _f in inventory.compare(_base, result(OWN))] == [
            ('removed', '夹具 env', 'up == 1'), ('removed', '夹具 env', 'users == 3')]
        # a narrower run may not have asked for it, and one that failed says nothing of what it did not reach
        assert inventory.compare(_base, result(OWN, selector='tests/a.py')) == []
        assert inventory.compare(_base, result(OWN + shared('env', 'up == 1', ok=False))) == []

    def test_a_baseline_from_before_holds_them_under_a_case(self):
        _base = {'version': 1, 'selector': 'tests', 'cases': {
            't.py::a': {'state': 'passed', 'claims': ['a == 1', 'up == 1', 'gone == 1']}}}
        _found = inventory.compare(_base, result(OWN + shared('env', 'up == 1')))
        assert [(_f.kind, _f.before) for _f in _found] == [('removed', 'gone == 1')]

    def test_what_is_kept_when_accepting(self):
        _old = inventory.build(result(OWN + shared('env', 'up == 1') + shared('db', 'rows == 3')))
        _part = inventory.updated(_old, result(OWN + shared('env', 'up == 2'), selector='tests/a.py'))
        assert _part['fixtures'] == {'env': ['up == 2'], 'db': ['rows == 3']}        # `db` was not asked for
        _all = inventory.updated(_old, result(OWN + shared('env', 'up == 2')))
        assert _all['fixtures'] == {'env': ['up == 2']}
        assert 'fixtures' not in inventory.updated(_old, result(OWN))

    def test_a_gap_a_fixture_declared_is_no_judgement_and_stops_nothing(self):
        _gap = [{'name': 'no refunds', 'claim': 'no refunds', 'ok': False, 'kind': 'gap', 'fixture': 'env'}]
        assert inventory.build(result(OWN + shared('env', 'up == 1') + _gap))['fixtures'] == {'env': ['up == 1']}

    def test_a_suite_without_any_has_the_file_it_had(self):
        assert set(inventory.build(result(OWN))) == {'version', 'selector', 'cases'}
        # nor one whose judgement did not hold: it stopped there
        assert 'fixtures' not in inventory.build(result(OWN + shared('env', 'up == 1', ok=False)))


class TestAFailureExpected:

    BODY = '''
        import pytest
        from ipandora.core.assertion import assert_all, that

        @pytest.mark.xfail(reason='#12: answers 500')
        def test_known():
            assert_all(that(500, 'status') == 200)

        @pytest.mark.xfail
        def test_no_reason():
            assert_all(that(500, 'status') == 200)

        @pytest.mark.xfail(reason='#13')
        def test_fixed():
            assert_all(that(200, 'status') == 200)

        @pytest.mark.xfail(strict=True, reason='#14')
        def test_fixed_strict():
            assert_all(that(200, 'status') == 200)

        def test_skipped():
            pytest.skip('no account')
    '''

    def test_it_is_said_to_be_that_and_blamed_on_nothing(self, tmp_path):
        _run = quiet(suite(tmp_path, self.BODY))
        _by = {_c.name: _c for _c in _run.cases}
        assert [(_c.outcome, _c.xfail) for _c in _run.cases] == [
            ('skipped', '#12: answers 500'), ('skipped', '没有写理由'), ('passed', '#13'), ('failed', ''), ('skipped', '')]
        assert _by['test_known'].message == '预期失败（xfail）：#12: answers 500'
        _report = build_from_run(_run)
        _cases = {_c.name: _c for _c in _report.cases}
        assert (_cases['test_known'].category, _cases['test_known'].reason) == ('', '')
        assert _cases['test_skipped'].category == 'data' and _cases['test_fixed_strict'].category == 'harness'
        # it ran: only the other skip told nothing
        assert [_c.name for _c in _report.inconclusive] == ['test_skipped']
        assert _report.pass_rate_basis['not_counted'] == {'skipped': 3}
        _junit = to_junit(_report)
        assert 'type="xfail"' in _junit and '预期失败：用例执行了' in _junit and 'type="precondition"' in _junit

    def test_the_terminal_lists_them(self, tmp_path, capsys):
        import os
        import subprocess
        import sys
        _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'run', suite(tmp_path, self.BODY), '--no-baseline'],
                               capture_output=True, text=True, timeout=180,
                               env=dict(os.environ, IPANDORA_REPORTS_DIR=str(tmp_path / 'reports')))
        _lines = [_l.strip() for _l in _done.stdout.splitlines()]
        _at = _lines.index('2 条预期失败（xfail），不计入通过率：')
        assert _lines[_at + 1].endswith('::test_known  「#12: answers 500」')
        _at = _lines.index('1 条标了 xfail 却通过了：缺陷可能已经修好，去掉标记：')
        assert _lines[_at + 1].endswith('::test_fixed  「#13」')
        assert '1 条什么都没测到，不计入通过率' in _lines


class TestSeveralTargets:

    def test_two_files_and_a_nodeid(self, tmp_path):
        _a = suite(tmp_path, 'def test_a():\n    assert 1 < 2\n', 'test_a.py')
        _b = suite(tmp_path, 'def test_b():\n    assert 1 < 2\ndef test_c():\n    assert 1 < 2\n', 'test_b.py')
        _run = quiet([_a, _b + '::test_c'])
        assert [_c.name for _c in _run.cases] == ['test_a', 'test_c']
        assert _run.selector == '{} {}::test_c'.format(_a, _b)

    def test_expressions_are_not_mixed_in(self, tmp_path):
        with pytest.raises(ValueError, match="not one of these is: 'login'. A -k expression is given alone"):
            quiet([suite(tmp_path, ''), 'login'])

    def test_one_in_a_list_is_as_one(self, tmp_path):
        _a = suite(tmp_path, 'def test_a():\n    assert 1 < 2\n')
        assert quiet([_a]).selector == quiet(_a).selector == _a
