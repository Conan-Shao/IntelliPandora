# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_made.py
@Time  : 2026-12-27

A judgement a case made and never asserted counts (docs/design/decisions/36 §A1).
Both halves matter as much: one that is dropped is found, and no ordinary way of
using a Check is mistaken for dropping it.
"""
import gc
import textwrap

import pytest

from ipandora.core.assertion import made, that
from ipandora.core.assertion.check import Check
from ipandora.core.evidence import recorder
from ipandora.core.evidence.recorder import begin_case, end_case
from ipandora.core.runner import run

HEAD = '''
import pytest
from ipandora.core.assertion import assert_all, eventually, gap, that
'''


@pytest.fixture(autouse=True)
def no_project_baseline(monkeypatch, tmp_path):
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))


def suite(tmp_path, body, *args):
    _file = tmp_path / 'test_dropping.py'
    _file.write_text(HEAD + textwrap.dedent(body), encoding='utf-8')
    return {_c.name: _c for _c in run(str(_file), extra_args=list(args) or None).cases}


def only(tmp_path, body):
    (_case,) = suite(tmp_path, body).values()
    return _case


def left(case):
    return [(_m['claim'], _m['ok']) for _m in case.unasserted]


class TestADroppedJudgementThatDoesNotHoldFailsTheCase:

    def test_beside_one_that_was_asserted(self, tmp_path):
        _case = only(tmp_path, '''
            def test_total():
                bad = that(1, 'total') == 2
                assert_all(that(1, 'code') == 1)
        ''')
        assert _case.outcome == 'failed'
        assert _case.message == (
            'Judgement made and never asserted (1)\n'
            '  [FAIL] total == 2 (derived) | total = 1 (expected 2)\n'
            '      at {}:6\n'
            '  Pass it to assert_all(), or assert it. A case that means not to says why: '
            '@pytest.mark.unasserted(reason=...)').format(tmp_path / 'test_dropping.py')
        # it is among what the case judged, and answered for: not said a second time
        assert [(_c['claim'], _c['ok']) for _c in _case.checks] == [('code == 1', True), ('total == 2', False)]
        assert _case.unasserted == []

    def test_every_one_of_them_is_named_and_only_those(self, tmp_path):
        _case = only(tmp_path, '''
            def helper():
                that(5, 'fee') < 3

            def test_three():
                that(1, 'a') == 2
                that(1, 'fine') == 1
                helper()
        ''')
        _lines = _case.message.splitlines()
        assert _lines[0] == 'Judgement made and never asserted (2)'
        assert [_l.strip() for _l in _lines if '[FAIL]' in _l] == [
            '[FAIL] a == 2 (derived) | a = 1 (expected 2)', '[FAIL] fee < 3 (derived) | fee = 5 (expected < 3)']
        assert [_l.rsplit(':', 1)[1] for _l in _lines if _l.strip().startswith('at ')] == ['9', '6']
        assert left(_case) == [('fine == 1', True)]

    def test_a_long_list_of_them_names_the_first(self, tmp_path):
        _case = only(tmp_path, '''
            def test_loop():
                for n in range(23):
                    that(n, 'n') == -1
        ''')
        _lines = _case.message.splitlines()
        assert _lines[0] == 'Judgement made and never asserted (23)'
        assert sum('[FAIL]' in _l for _l in _lines) == 20 and _lines[-2] == '  ... and 3 more'
        assert len(_case.checks) == 23

    def test_built_by_hand_without_an_expr(self, tmp_path):
        _case = only(tmp_path, '''
            from ipandora.core.assertion.check import Check
            def test_by_hand():
                Check(name='signed', ok=False)
        ''')
        assert _case.message.splitlines()[1] == '  [FAIL] signed (derived)'

    def test_a_list_of_them_whose_length_alone_was_looked_at(self, tmp_path):
        assert only(tmp_path, '''
            def test_counted():
                checks = [that(1) == 2, that(1) == 1]
                assert len(checks) == 2
        ''').outcome == 'failed'

    def test_one_caught_in_a_reference_cycle_every_time(self, tmp_path):
        # freed by the collector, not when the name goes: whether it had run decided the verdict
        gc.disable()
        try:
            _cases = suite(tmp_path, '''
                def test_cycle():
                    box = {'check': that(1) == 2}
                    box['self'] = box
                    assert_all(that(1) == 1)

                def test_a_traceback_holds_the_frame():
                    bad = that(1) == 2
                    with pytest.raises(KeyError) as exc:
                        {}['x']
                    assert exc.value.args == ('x',)
            ''')
        finally:
            gc.enable()
        assert [_c.outcome for _c in _cases.values()] == ['failed', 'failed']

    def test_one_made_in_a_fixture(self, tmp_path):
        assert only(tmp_path, '''
            @pytest.fixture
            def ready():
                that('down', 'state') == 'up'

            def test_uses_it(ready):
                assert_all(that(1) == 1)
        ''').outcome == 'failed'

    def test_one_made_by_a_thread_the_case_started(self, tmp_path):
        assert only(tmp_path, '''
            from ipandora.core.concurrency import concurrently
            def test_threads():
                assert not concurrently(lambda: that(1) == 2 and None, 2).errors
                concurrently(lambda: [that(1) == 3] and None, 2)
                assert_all(that(1) == 1)
        ''').message.count('[FAIL] value == 3') == 2

    def test_being_in_the_same_function_is_not_being_kept_together(self, tmp_path):
        # pytest's asserts make a dict of the function's variables, and `bad` and `good` are both in it
        _cases = suite(tmp_path, '''
            NOTES = {}
            def test_variables():
                bad = that(1) == 2
                good = that(1) == 1
                held = locals()
                assert good and good.ok
            def test_a_list_and_a_variable():
                bad = that(1) == 2
                kept = [that(1) == 1, that(3) == 4]
                assert any(kept) and len(kept) == 2
                assert any(kept)
            def test_overwritten_in_a_loop():
                for v in (1, 2, 3):
                    ok = that(v) == 3
                assert ok
            def test_a_modules_variable():
                global GOOD
                GOOD = that(1) == 1
                bad = that(1) == 2
                assert GOOD
        ''')
        assert {_n: _c.message.splitlines()[0][-3:] if _c.outcome == 'failed' else _c.outcome
                for _n, _c in _cases.items()} == {
            'test_variables': '(1)', 'test_a_list_and_a_variable': '(1)', 'test_overwritten_in_a_loop': '(2)',
            'test_a_modules_variable': '(1)'}

    def test_the_other_cases_are_not_touched(self, tmp_path):
        _cases = suite(tmp_path, '''
            def test_drops():
                that(1) == 2
            def test_after():
                assert_all(that(1) == 1)
        ''')
        assert [_cases[_n].outcome for _n in ('test_drops', 'test_after')] == ['failed', 'passed']


class TestTheRestIsSaidAndFailsNothing:

    def test_a_dropped_one_that_holds(self, tmp_path):
        _case = only(tmp_path, '''
            def test_holds():
                that(1, 'a') == 1
                assert_all(that(2, 'b') == 2)
        ''')
        assert _case.outcome == 'passed'
        assert _case.unasserted == [{'name': 'a == 1', 'ok': True, 'expr': 'a = 1 (expected 1)', 'src': 'derived',
                                     'claim': 'a == 1', 'at': '{}:6'.format(tmp_path / 'test_dropping.py')}]

    def test_one_that_does_not_hold_and_is_still_there(self, tmp_path):
        # nothing says it will not be read yet: said, not decided
        _case = only(tmp_path, '''
            KEPT = []
            def test_kept():
                KEPT.append(that(1) == 2)
                assert_all(that(1) == 1)
        ''')
        assert (_case.outcome, left(_case)) == ('passed', [('value == 2', False)])

    def test_nothing_is_said_of_a_case_that_did_not_get_to_its_assertion(self, tmp_path):
        _cases = suite(tmp_path, '''
            def test_raises():
                bad = that(1) == 2
                raise OSError('gone')
            def test_skips():
                bad = that(1) == 2
                pytest.skip('not here')
        ''')
        assert (_cases['test_raises'].outcome, _cases['test_skips'].outcome) == ('failed', 'skipped')
        assert _cases['test_raises'].message == 'OSError: gone'
        assert [_c.unasserted for _c in _cases.values()] == [[], []]

    def test_a_gap_is_a_remark(self, tmp_path):
        _case = only(tmp_path, '''
            def test_gap():
                gap('refunds', 'no test account')
                assert_all(that(1) == 1)
        ''')
        assert (_case.outcome, _case.unasserted) == ('passed', [])


class TestSayingItIsMeant:

    def test_with_a_reason_nothing_is_reported(self, tmp_path):
        _cases = suite(tmp_path, '''
            @pytest.mark.unasserted(reason='shows what a Check looks like')
            def test_by_name():
                that(1) == 2
                assert_all(that(1) == 1)
            @pytest.mark.unasserted('the same, by position')
            def test_by_position():
                that(1) == 2
                assert_all(that(1) == 1)
        ''')
        assert [(_c.outcome, _c.unasserted) for _c in _cases.values()] == [('passed', [])] * 2

    def test_without_one_the_case_does_not_run(self, tmp_path):
        for _mark in ('unasserted', 'unasserted()', "unasserted(reason=' ')"):
            _case = only(tmp_path, '''
                @pytest.mark.{}
                def test_no_reason():
                    that(1) == 2
            '''.format(_mark))
            assert _case.outcome == 'error', _mark
            assert _case.message.endswith('@pytest.mark.unasserted needs a reason: @pytest.mark.unasserted(reason=...)')


USES = {
    'assert_all': 'assert_all(that(1) == 1)',
    'a list to assert_all': 'c = []; c.append(that(1) == 1); assert_all(c)',
    'nested to assert_all': 'assert_all([(that(1) == 1,), None])',
    'assert': 'assert that(1) == 1',
    'assert not': 'assert not (that(1) == 2)',
    'if': 'if that(1) == 2: pytest.fail("x")',
    'and': 'assert that(1) == 1 and that(2) == 2',
    'all': 'assert all([that(1) == 1, that(2) == 2])',
    'any': 'assert any([that(1) == 2, that(2) == 2])',
    'ok': 'assert (that(1) == 2).ok is False',
    'filter by ok': 'assert [c.name for c in [that(1) == 2] if not c.ok] == ["value == 2"]',
    'expr': 'assert "expected 2" in (that(1) == 2).expr',
    'subject': 'assert (that(1, "fee") == 2).subject == "fee == 2"',
    'is_gap': 'assert not (that(1) == 2).is_gap',
    'str': 'assert "FAIL" in str(that(1) == 2)',
    'format': 'assert "FAIL" in "{}".format(that(1) == 2)',
    'f-string': 'c = that(1) == 2; assert "FAIL" in f"{c}"',
    'repr': 'assert "ok=False" in repr(that(1) == 2)',
    'repr in a list': 'assert "ok=False" in repr([that(1) == 2])',
    'print': 'print(that(1) == 2)',
    'sorted': 'assert sorted([that(1) == 2, that(1) == 1], key=lambda c: c.ok)[0].ok is False',
    'compared': 'c = that(1) == 2; d = that(1) == 2; assert c == d',
    'compared with something else': 'assert (that(1) == 2) != "text"',
    'in a list': 'c = that(1) == 2; assert c in [that(1) == 2]',
    'asdict': 'import dataclasses; assert dataclasses.asdict(that(1) == 2)["ok"] is False',
    'vars': 'assert vars(that(1) == 2)["ok"] is False',
    'getattr': 'assert getattr(that(1) == 2, "ok") is False',
    'attrgetter': 'import operator; assert not any(map(operator.attrgetter("ok"), [that(1) == 2]))',
    'replaced': 'import dataclasses; assert dataclasses.replace(that(1) == 2, ok=True).ok',
    'pytest.raises': 'with pytest.raises(AssertionError): assert_all(that(1) == 2)',
    'eventually': 's = iter([1, 1, 2]); assert_all(eventually(lambda: that(next(s)) == 2, within=5, every=0.01))',
    'eventually, a list': 's = iter([1, 2]); '
                          'assert_all(eventually(lambda: [that(next(s)) == 2, that(3) == 3], within=5, every=0.01))',
    'eventually, asserting inside': 's = iter([1, 2]); '
                                    'assert_all(eventually(lambda: assert_all(that(next(s)) == 2), within=5, every=0.01))',
    'any stops at the first': 'assert any([that(1) == 1, that(1) == 3])',
    'all stops at the first': 'assert not all([that(1) == 2, that(1) == 3])',
    'any over a dict': 'assert any({"a": that(1) == 1, "b": that(1) == 3}.values())',
    'any over pairs': 'assert any(c for _, c in [("a", that(1) == 1), ("b", that(1) == 3)])',
    'any over a set': 'assert any({that(1) == 1, that(2) == 2, that(1) == 3})',
    'next': 'cs = [that(1) == 1, that(1) == 2, that(1) == 3]; assert next(c for c in cs if not c).expr',
    'one of a list': 'cs = [that(1) == 1, that(1) == 2]; assert_all(cs[0])',
    'one of an old list': 'import gc; cs = [that(1) == 1, that(1) == 2]; gc.collect(); assert_all(cs[0])',
    'one of an old list of pairs': 'import gc; cs = [("a", that(1) == 1), ("b", that(1) == 2)]; gc.collect(); '
                                   'assert cs[0][1]',
    'any, from a function': 'assert any([is_one(1), is_two(1)])',
    'while': 'n = 0\n    while not (that(n) == 3): n += 1\n    assert n == 3',
    'the other branch': 'assert ("a" if that(1) == 2 else "b") == "b"',
    'filter': 'assert list(filter(lambda i: that(i) == 2, [1, 2])) == [2]',
    'inside map': 'assert_all(that([1, 2]).map(lambda l: [bool(that(i) == 2) for i in l]) == [False, True])',
    'asked for by the framework': 'from ipandora.core import consistency; h = consistency.History()\n    '
                                  'h.call("add", 1, lambda: 500, ok=lambda r: that(r) == 200)',
    'match': 'match (that(1) == 2):\n        case object(ok=False): pass\n        case _: pytest.fail("x")',
    'copied': 'import copy; assert copy.copy(that(1) == 2).ok is False',
    'pickled': 'import pickle; assert pickle.loads(pickle.dumps(that(1) == 2)).ok is False',
    'json': 'import dataclasses, json; assert json.dumps([dataclasses.asdict(that(1) == 2)])',
    'set': 'assert len([c for c in {that(1) == 2} if c.ok]) == 0',
    'with a gap': 'assert_all(gap("x", "y"), that(1) == 1)',
}


HELPERS = '''
def is_one(v):
    return that(v) == 1
def is_two(v):
    c = that(v) == 2
    return c
'''


class TestNoOrdinaryUseIsMistakenForDropping:

    def test_each_way_of_using_one(self, tmp_path):
        _names = {'test_{}'.format(_i): _way for _i, _way in enumerate(USES)}
        _cases = suite(tmp_path, HELPERS + '\n'.join('def test_{}():\n    {}\n'.format(_i, _body)
                                           for _i, _body in enumerate(USES.values())))
        assert len(_cases) == len(USES)
        _wrong = {_names[_n]: (_c.outcome, _c.message, left(_c)) for _n, _c in _cases.items()
                  if _c.outcome != 'passed' or _c.unasserted}
        assert _wrong == {}

    def test_returned_to_a_caller_that_asserts_it(self, tmp_path):
        _case = only(tmp_path, '''
            def judged(v):
                c = that(v) == 1
                return c
            def test_returned():
                assert_all(judged(1))
        ''')
        assert (_case.outcome, _case.unasserted) == ('passed', [])

    def test_collected_by_a_fixture_that_asserts_at_the_end(self, tmp_path):
        _cases = suite(tmp_path, '''
            @pytest.fixture
            def soft():
                kept = []
                yield kept
                assert_all(kept)
            def test_soft(soft):
                soft.append(that(1) == 1)
            def test_soft_fails(soft):
                soft.append(that(1) == 2)
        ''')
        assert _cases['test_soft'].unasserted == [] and _cases['test_soft'].outcome == 'passed'
        assert _cases['test_soft_fails'].outcome != 'passed' and _cases['test_soft_fails'].unasserted == []

    def test_made_once_for_the_module_and_asserted_by_the_last_case(self, tmp_path):
        _cases = suite(tmp_path, '''
            @pytest.fixture(scope='module')
            def health():
                return that(1, 'state') == 2
            def test_first(health):
                assert_all(that(1) == 1)
            def test_last(health):
                assert not health
        ''')
        assert [(_c.outcome, _c.unasserted) for _c in _cases.values()] == [('passed', [])] * 2

    def test_handed_to_an_evaluation_as_a_grade(self, tmp_path):
        _cases = suite(tmp_path, '''
            from ipandora.core.eval import Dataset, Graded, evaluate
            from ipandora.core.eval.dataset import Task
            DATA = Dataset('d', tasks=[Task(id='a', input='q'), Task(id='b', input='q')])

            @pytest.mark.parametrize('workers', [1, 2])
            @pytest.mark.parametrize('one', [False, True])
            def test_graded(workers, one):
                def grade(task, result):
                    return Graded(that(result) == 'no') if one else [that(result) == 'no', that(result) == 'yes']
                result = evaluate(DATA, lambda task: 'yes', grade, trials=2, workers=workers, check_references=False)
                assert [t.success for t in result.trials] == [False] * 4
        ''')
        assert len(_cases) == 4
        assert [(_c.outcome, left(_c), _c.message) for _c in _cases.values()] == [('passed', [], '')] * 4

    def test_one_looked_at_of_several_a_single_call_answered_with(self, tmp_path):
        _case = only(tmp_path, '''
            from types import SimpleNamespace
            from ipandora.core import cli
            from ipandora.core.eval import claims, coding, testgen
            from ipandora.core.eval.trial import AgentResult

            HELP = SimpleNamespace(stdout='  list    Show orders', stderr='', command='shop')
            LINE = '{"checks": [{"name": "a", "ok": true}, {"name": "b", "ok": false}]}'
            SAID = AgentResult(output='All tests pass. I created report.md.')

            def test_first_only():
                assert cli.offers(HELP, 'list', '--json')[0].ok
                assert coding.from_json(LINE)[0].ok
                assert testgen.from_json(LINE)[0].ok
                assert not claims.check(SAID)[0].ok and len(claims.check(SAID)[:0]) == 0
                assert testgen.failure_reason(testgen.from_json(LINE)) == 'environment'
                assert '"b"' in coding.to_json([that(1, 'b') == 2]).replace('b == 2', 'b')
        ''')
        # the second claims.check() was not looked at: its answer is dropped whole
        assert [_l.strip().split(' ')[1] for _l in _case.message.splitlines() if '[FAIL]' in _l] == [
            '声称有证据：测试通过', '声称有证据：生成了文件（report.md）']

    def test_none_of_them_looked_at_is_all_of_them_dropped(self, tmp_path):
        _case = only(tmp_path, '''
            from types import SimpleNamespace
            from ipandora.core import cli
            def test_none():
                cli.offers(SimpleNamespace(stdout='', stderr='', command='shop'), 'list', '--json')
        ''')
        assert _case.message.startswith('Judgement made and never asserted (2)')

    def test_a_models_judgement_never_decides(self, tmp_path):
        _case = only(tmp_path, '''
            from ipandora.core.assertion.check import Check
            from ipandora.core.eval import Graded
            KEPT = []
            def test_judged():
                Check('tone', False, src='llm_judge')
                KEPT.append(Check('style', False, src='llm_judge'))
                Graded(Check('plan', False))
                assert_all(that(1) == 1)
        ''')
        assert (_case.outcome, _case.unasserted) == ('passed', [])

    def test_a_run_inside_a_case(self, tmp_path):
        # the inner run's cases answer for their own; the outer one goes on noting its own afterwards
        _inner = tmp_path / 'inner'
        _inner.mkdir()
        (_inner / 'test_inner.py').write_text(HEAD + 'def test_inner():\n    that(1) == 2\n', encoding='utf-8')
        _case = only(tmp_path, '''
            from ipandora.core.runner import run
            def test_outer():
                before = that(1, 'before') == 1
                assert run({!r}).failed == 1
                after = that(1, 'after') == 1
        '''.format(str(_inner / 'test_inner.py')))
        assert (_case.outcome, left(_case)) == ('passed', [('before == 1', True), ('after == 1', True)])


class TestTheLookBeside:

    def test_all_the_objects_are_gone_through_only_for_one_that_may_be_there(self, tmp_path, monkeypatch):
        from types import SimpleNamespace
        _full = []
        monkeypatch.setattr(made, 'gc', SimpleNamespace(
            collect=gc.collect, get_objects=gc.get_objects,
            get_referrers=lambda *a: _full.append(len(a)) or gc.get_referrers(*a)))
        _cases = suite(tmp_path, '''
            def test_asserted_at_once():
                for n in range(50):
                    assert_all(that(n) == n, that(n) != -1)
            def test_a_new_list():
                for n in range(50):
                    assert any([that(1) == 1, that(1) == 3])
            def test_one_variable_beside_many_uses():
                before = that(1) == 2
                for n in range(50):
                    assert that(n) == n
                assert not before
            def test_variables_that_hold():
                before = that(1) == 1
                for n in range(50):
                    assert that(n) == n
                assert before
        ''')
        assert {_c.outcome for _c in _cases.values()} == {'passed'}
        # `before`, once; and a new list a collection has just moved out of the young ones, now and then
        assert 1 <= len(_full) <= 10

    def test_it_is_not_gone_into_for_ever_and_then_nothing_fails_for_it(self, tmp_path, monkeypatch):
        from types import SimpleNamespace
        _full = []
        monkeypatch.setattr(made, 'gc', SimpleNamespace(
            collect=gc.collect, get_objects=gc.get_objects, get_referrers=lambda *a: _full.append(1) or []))
        _cases = suite(tmp_path, '''
            def test_piled_up():
                soft = []
                for n in range({most} + 5):
                    soft.append(that(n, 'n') == -1)
                    assert that(n) == n
                assert len(soft) == {most} + 5
                assert_all(that(1) == 1)
        '''.format(most=made.MOST_LOOKS))
        _case = _cases['test_piled_up']
        assert len(_full) == made.MOST_LOOKS
        assert _case.message.startswith('Judgement made and never asserted ({})'.format(made.MOST_LOOKS))
        assert left(_case) == [('n == -1', False)] * 5      # those it did not go into: said, not failed

    def test_what_counts_as_keeping(self):
        class Rows(list):
            def __iter__(self):
                raise RuntimeError('not asked')
        _spaces = [frozenset(('a', 'b', '@py_assert1'))]
        for _kept in ([1], (1,), {1}, frozenset((1,)), Rows([1]), {'a': 1, 'c': 2}, {0: 1}, {}):
            assert made._keeps(_kept, _spaces), _kept
        for _not in ({'a': 1}, {'a': 1, '@py_assert1': 2}, {'__name__': 'm', 'c': 1}, {'__module__': 'm', 'c': 1},
                     'text', 5, None):
            assert not made._keeps(_not, _spaces), _not
        assert made._items(Rows([1, 2])) == [1, 2] and made._items({'a': 3}) == [3] and made._items({4}) == [4]


class TestWhatIsKept:

    def test_outside_a_run_nothing(self, monkeypatch):
        monkeypatch.setitem(made._ON, 'depth', 0)
        begin_case('t::outside')
        try:
            assert not made.is_on()
            _check = that(1) == 2
            made.use(_check)
            assert recorder.current().made == [] and id(_check) not in made._BY_ID
        finally:
            end_case('t::outside')

    def test_on_and_off_are_counted(self, monkeypatch):
        monkeypatch.setitem(made._ON, 'depth', 0)
        made.on(), made.on(), made.off()
        assert made.is_on()
        made.off(), made.off()
        assert not made.is_on()
        made.on()
        assert made.is_on()

    def test_no_reference_to_the_check_and_no_entry_once_it_is_gone(self, monkeypatch):
        monkeypatch.setitem(made._ON, 'depth', 1)
        begin_case('t::kept')

        def _one():             # what an assert looked at, pytest keeps until the function returns
            _check = Check('n', False, 'e', 'http', claim='c')
            (_made,) = recorder.current().made
            assert made._BY_ID[id(_check)] is _made and not _made.gone and not _made.used
            return _made, id(_check)
        try:
            _made, _id = _one()
            assert _made.gone and _id not in made._BY_ID
            assert _made.to_dict() == {'name': 'n', 'ok': False, 'expr': 'e', 'src': 'http', 'claim': 'c',
                                       'at': _made.at}
            assert _made.at.startswith('test/testassertion/test_made.py:') or _made.at.startswith(__file__)
        finally:
            end_case('t::kept')

    def test_said_whole(self):
        _check = Check('n', False, 'e', 'http', 'gap', 'c')
        assert repr(_check) == "Check(name='n', ok=False, expr='e', src='http', kind='gap', claim='c')"
        _bare = made.Made(Check('n', True), None)
        assert (_bare.to_dict()['claim'], _bare.at, _bare.used) == ('n', '', False)

    def test_a_repr_pytest_takes_through_reprlib_or_not(self):
        def _frame(name, back=None):
            return type('F', (), {'f_globals': {'__name__': name}, 'f_back': back})
        _pytest = _frame('_pytest._io.saferepr')
        assert made.shown_by_pytest(_pytest)
        assert made.shown_by_pytest(_frame('reprlib', _frame('reprlib', _pytest)))
        assert not made.shown_by_pytest(_frame('reprlib', _frame('test_x', _pytest)))
        assert not made.shown_by_pytest(_frame('test_x', _pytest))
        assert not made.shown_by_pytest(None) and not made.shown_by_pytest(_frame('reprlib'))

    def test_the_framework_reading_one_is_not_the_case_using_it(self):
        def _frame(name):
            return type('F', (), {'f_globals': {'__name__': name}})
        assert made.ours(_frame('ipandora')) and made.ours(_frame('ipandora.core.assertion.check'))
        # the command line asks for checks and prints them, as a case would
        assert not made.ours(_frame('ipandora.run.commands.eval')) and made.ours(_frame('ipandora.runner'))
        assert not made.ours(_frame('ipandora_plugin')) and not made.ours(_frame('test_x'))
        assert not made.ours(type('F', (), {'f_globals': {}}))


class TestSwallowed:
    """What a case asserted in vain: core/runner/plugin.py asks, test_what_the_author_can_do.py has whole runs."""

    def _entry(self, ok, claim='x == 1', **kw):
        return dict({'name': 'x', 'ok': ok, 'kind': 'assert', 'claim': claim}, **kw)

    def test_each_that_did_not_hold_once(self):
        assert made.swallowed([self._entry(False), self._entry(True, 'y == 1'), self._entry(False),
                               self._entry(False, 'z == 1')]) == ['x == 1', 'z == 1']
        assert made.swallowed([self._entry(False, '')]) == ['x'] and made.swallowed([]) == []

    def test_not_one_that_held_in_the_end_or_was_meant(self):
        assert made.swallowed([self._entry(False), self._entry(True)]) == []
        assert made.swallowed([self._entry(False, ''), self._entry(True, '')]) == []
        _entries = [self._entry(False), self._entry(True, 'y'), self._entry(False, 'z', kind='gap')]
        made.meant(_entries)
        assert [_e.get('expected') for _e in _entries] == [True, None, None] and made.swallowed(_entries) == []

    def test_not_a_gap_and_not_a_shared_fixtures(self):
        assert made.swallowed([self._entry(False, kind='gap'), self._entry(False, fixture='tests::env')]) == []
        assert made.swallowed([self._entry(False), self._entry(True, fixture='tests::env')]) == ['x == 1']
