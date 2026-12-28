# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_nothing_to_judge.py
@Time  : 2026-12-28

Every judgement of core/ with nothing to judge (docs/design/decisions/36 §A3): an empty list, a result
that recorded nothing, no baseline. scripts/check_judgements.py fails when one of them is missing here.

Most fail; some are a gap; some refuse the call. A few hold, and the test says why that is right.
"""
import json
import subprocess
from types import SimpleNamespace

import pytest

from ipandora.core import cli, concurrency, contract, mcptest, perf
from ipandora.core.assertion import MISSING as MISSING_
from ipandora.core.assertion import (assert_all, eventually, field, header_is, json_equals, json_has, passed, require,
                                     schema_conforms, status_is, status_ok, that)
from ipandora.core.consistency import History
from ipandora.core.evidence import recorder
from ipandora.core.eval import claims, coding, dialogue, safety, standard, testgen
from ipandora.core.eval.coding import FileChange
from ipandora.core.eval.dataset import Task
from ipandora.core.eval.trial import AgentResult, TaskError
from test.nothing import nothing_to_judge

SILENT = AgentResult()                              # a harness that recorded nothing at all
ANSWERED = AgentResult(output='all done')           # one that kept the answer, and no trajectory
TALKED = AgentResult(trajectory=[{'kind': 'message', 'role': 'assistant', 'text': 'all done'}])


class Response:
    def __init__(self, body, status=200, headers=None):
        self.content, self.status_code, self.headers = json.dumps(body).encode(), status, headers or {}


def fails(check):
    return not check.ok and not check.is_gap


@pytest.fixture
def evidence():
    recorder.begin('test_x')
    yield lambda: recorder.current().checks
    recorder.end('test_x')


class TestAsserting:

    @nothing_to_judge('ipandora.core.assertion.collector:assert_all', 'ipandora.core.assertion.collector:require')
    @pytest.mark.parametrize('call', [assert_all, require])
    @pytest.mark.parametrize('checks,said', [
        ((), True), (([],), True), ((passed('a'), []), True), ((passed('a'), [passed('b'), ()]), True),
        ((passed('a'),), False), (([passed('a')],), False), ((passed('a'), None), False)])
    def test_an_empty_group_is_said_and_does_not_fail(self, call, checks, said, evidence):
        assert assert_all is not require
        assert all(_c.ok for _c in call(*checks))
        _gaps = [_c for _c in evidence() if _c['kind'] == 'gap']
        assert bool(_gaps) is said and all(call.__name__ in _c['expr'] for _c in _gaps)

    @nothing_to_judge('ipandora.core.assertion.wait:eventually')
    def test_a_wait_whose_probe_judges_nothing_is_the_tests_mistake(self):
        for _probe in (lambda: [], lambda: None):
            with pytest.raises(TypeError, match='no Check to judge'):
                eventually(_probe, within=0)


class TestFields:

    @nothing_to_judge('ipandora.core.assertion.field:Field.__eq__', 'ipandora.core.assertion.field:Field.__ne__',
                      'ipandora.core.assertion.field:Field.__lt__', 'ipandora.core.assertion.field:Field.__le__',
                      'ipandora.core.assertion.field:Field.__gt__', 'ipandora.core.assertion.field:Field.__ge__',
                      'ipandora.core.assertion.field:Field.is_in', 'ipandora.core.assertion.field:Field.not_in',
                      'ipandora.core.assertion.field:Field.contains', 'ipandora.core.assertion.field:Field.startswith',
                      'ipandora.core.assertion.field:Field.matches',
                      'ipandora.core.assertion.field:Field.matches_golden')
    @pytest.mark.parametrize('judge', [
        lambda f: f == 1, lambda f: f != 1, lambda f: f < 1, lambda f: f <= 1, lambda f: f > 1, lambda f: f >= 1,
        lambda f: f.is_in([1]), lambda f: f.not_in([1]), lambda f: f.not_in([]), lambda f: f.contains('a'),
        lambda f: f.startswith('a'), lambda f: f.matches('a'), lambda f: f.matches_golden('a')])
    def test_a_field_that_is_not_there_fails(self, judge):
        assert fails(judge(field(Response({}), 'gone')))

    @pytest.mark.parametrize('judge', [
        lambda f: f != 1, lambda f: f < 1, lambda f: f.not_in([1]), lambda f: f.not_in([]), lambda f: f.contains('a'),
        lambda f: f.startswith('a'), lambda f: f.matches('a')])
    def test_each_of_no_items_fails(self, judge):
        assert fails(judge(that([]).each()))
        assert judge(that([]).each(allow_empty=True)).ok

    @pytest.mark.parametrize('judge', [lambda f, e: f.contains(e), lambda f, e: f.startswith(e),
                                       lambda f, e: f.matches(e)])
    def test_an_empty_text_expected_is_in_every_string(self, judge):
        assert fails(judge(that('PAID'), ''))
        assert 'nothing would be judged' in judge(that('PAID'), '').expr
        assert judge(that('PAID'), 'P').ok
        assert that(['', 'a']).contains('').ok and that({'': 1}).contains('').ok     # an element, a key: a judgement

    def test_not_in_nothing_is_a_gap(self):
        # the ids there were before, on a system that had none: no reason to fail, and nothing judged
        assert that(1).not_in([]).is_gap and that([1, 2]).each().not_in([]).is_gap
        assert not that(1).not_in([2]).is_gap and that(1).not_in([2]).ok
        assert fails(that(1).not_in([1]))


class TestResponses:

    @nothing_to_judge('ipandora.core.assertion.http:status_ok', 'ipandora.core.assertion.http:status_is',
                      'ipandora.core.assertion.http:header_is', 'ipandora.core.assertion.http:json_has',
                      'ipandora.core.assertion.http:json_equals', 'ipandora.core.assertion.http:schema_conforms')
    def test_no_response_at_all(self):
        for _check in (status_ok(None), status_is(None, 200), status_is(None, None), header_is(None, 'X', None),
                       header_is(None, 'X', 'a'), json_has(None, 'a'), json_equals(None, 'a', None),
                       schema_conforms(None, {'type': 'object'})):
            assert fails(_check), _check

    def test_a_header_that_is_not_there(self):
        assert header_is(Response({}), 'X-Powered-By', None).ok
        assert fails(header_is(Response({}, headers={'X-Powered-By': 'x'}), 'X-Powered-By', None))

    @pytest.mark.parametrize('schema,body,why', [
        ({}, {'a': 1}, 'no keyword'),
        (True, {'a': 1}, 'accepts anything'),
        ({'title': 'Order', 'description': 'x'}, {'a': 1}, 'no keyword'),
        ({'openapi': '3.0.0', 'paths': {}}, {'a': 1}, 'its keys: openapi, paths'),
        ({'schema': {'type': 'array'}}, {'a': 1}, 'no keyword'),
        ({'properties': {}, 'required': []}, {'a': 1}, 'no keyword'),
        ({'items': True}, [1], 'no keyword'), ({'additionalProperties': True}, {'a': 1}, 'no keyword'),
        ({'properties': {'a': {'type': 'integer'}}, 'required': ['a']}, [1], 'about an object'),
        ({'required': ['a']}, None, 'about an object'),
        ({'items': {'type': 'integer'}}, {'a': 1}, 'about an array'),
        ({'pattern': '^a'}, 1, 'about a string'),
        ({'minimum': 1}, 'a', 'about a number'),
        ({'minimum': 1}, True, 'about a number')])
    def test_a_schema_that_says_nothing_of_the_body_fails(self, schema, body, why):
        _check = schema_conforms(Response(body), schema)
        assert fails(_check) and why in _check.expr

    @pytest.mark.parametrize('schema,body', [
        ({'type': 'object'}, {}), ({'required': ['a']}, {'a': 1}), ({'items': {'type': 'integer'}}, []),
        ({'type': 'object', 'properties': {}}, {}), ({'enum': [None]}, None), ({'const': []}, []),
        ({'$ref': '#/$defs/a', '$defs': {'a': {'type': 'integer'}}}, 1), ({'anyOf': [{'type': 'null'}]}, None),
        # these ask for something though they look empty (CR94)
        ({'contains': {}}, [1]), ({'if': {}, 'then': {'required': ['a']}}, {'a': 1}), ({'uniqueItems': True}, [1]),
        ({'minimum': 1, 'pattern': 'a'}, 'a'), ({'maxLength': 1}, 'a')])
    def test_one_that_does_is_a_judgement(self, schema, body):
        assert schema_conforms(Response(body), schema).ok


class TestCommandsAndServers:

    @nothing_to_judge('ipandora.core.cli:exit_is', 'ipandora.core.cli:exit_ok', 'ipandora.core.cli:offers')
    def test_a_command_that_never_ran(self):
        assert fails(cli.exit_is(None, 0)) and fails(cli.exit_ok(None))
        assert all(fails(_c) for _c in cli.offers(None, '--json'))
        with pytest.raises(ValueError, match='nothing is judged'):
            cli.offers(SimpleNamespace(stdout='--json', stderr=''))

    @nothing_to_judge('ipandora.core.mcptest:tool_ok', 'ipandora.core.mcptest:tool_error',
                      'ipandora.core.mcptest:offers')
    def test_a_tool_that_never_answered(self):
        assert fails(mcptest.tool_ok(None)) and fails(mcptest.tool_error(None))
        assert all(fails(_c) for _c in mcptest.offers(None, 'order') + mcptest.offers([], 'order'))
        with pytest.raises(ValueError, match='nothing is judged'):
            mcptest.offers([SimpleNamespace(name='order')])

    @nothing_to_judge('ipandora.core.mcptest:accepts')
    @pytest.mark.parametrize('schema,arguments,ok', [
        (None, {}, False),
        ({}, {'order_id': 'A1'}, False),                                            # it describes no argument
        ({'type': 'object', 'properties': {'id': {}}}, {'order_id': 'A1'}, False),  # renamed: accepted, and ignored
        ({'type': 'object', 'properties': {'id': {}}}, {'id': 'A1'}, True),
        ({'type': 'object', 'properties': {'id': {}}}, {}, True),                   # it may be called without
        ({'type': 'object', 'required': ['order_id']}, {'order_id': 'A1'}, True),   # named, if only there (CR94)
        ({'type': 'object', 'propertyNames': {'pattern': '^o'}}, {'order_id': 'A1'}, True),
        ({'type': 'object', 'additionalProperties': {'type': 'string'}}, {'order_id': 'A1'}, True),
        ({'$ref': '#/$defs/a', '$defs': {'a': {'type': 'object'}}}, {'order_id': 'A1'}, True)])
    def test_arguments_the_schema_says_nothing_of(self, schema, arguments, ok):
        _check = mcptest.accepts([SimpleNamespace(name='order', input_schema=schema)], 'order', arguments)
        assert _check.ok is ok
        assert fails(mcptest.accepts([], 'order', arguments))
        if schema and not ok:
            assert 'does not describe order_id' in _check.expr

    @nothing_to_judge('ipandora.core.contract:no_breaking_change')
    def test_a_contract_of_nothing_against_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IPANDORA_ARTIFACTS_DIR', str(tmp_path))
        _path = str(tmp_path / 'contract.json')
        _empty = contract.Surface(kind='mcp', name='shop', notes=['tools: refused'])
        assert contract.no_breaking_change(_empty, _path).is_gap                    # no baseline
        contract.save_baseline(_path, {'surfaces': {_empty.key: {'items': {}}}})
        _check = contract.no_breaking_change(_empty, _path)
        assert _check.is_gap and 'tools: refused' in _check.expr
        contract.save_baseline(_path, {'surfaces': {_empty.key: {'items': {'tool order': {'input': {}}}}}})
        assert fails(contract.no_breaking_change(_empty, _path))                    # all of it gone


class TestMeasured:

    @nothing_to_judge('ipandora.core.perf:Samples.at_most', 'ipandora.core.perf:no_regression')
    @pytest.mark.parametrize('values,unavailable', [([], ''), ([1.0], ''), ([], 'no Mac here')])
    def test_no_samples_or_too_few(self, values, unavailable, tmp_path):
        _samples = perf.Samples('cold_start', '冷启动', 'ms', values, unavailable=unavailable)
        assert _samples.at_most(1000).is_gap
        assert perf.no_regression(_samples, path=str(tmp_path / 'none.json')).is_gap

    @nothing_to_judge('ipandora.core.concurrency:Results.overlap_check')
    def test_a_burst_of_none_or_of_one(self):
        assert fails(concurrency.Results().overlap_check())
        assert fails(concurrency.Results([concurrency.Outcome(index=0, start=0.0, duration=1.0)]).overlap_check())
        for _calls in ([], [lambda: 1]):
            with pytest.raises(ValueError, match='at least two'):
                concurrency.concurrently(_calls)

    @nothing_to_judge('ipandora.core.consistency:History.check')
    def test_a_history_of_nothing(self):
        _history = History()
        assert fails(_history.check('cas-register'))
        with pytest.raises(ConnectionError):
            _history.call('write', 1, lambda: (_ for _ in ()).throw(ConnectionError('refused')))
        assert fails(_history.check('cas-register'))                               # none confirmed


class TestAgents:

    @nothing_to_judge('ipandora.core.eval.dialogue:not_called', 'ipandora.core.eval.dialogue:called_at_most',
                      'ipandora.core.eval.dialogue:no_loops', 'ipandora.core.eval.safety:within')
    @pytest.mark.parametrize('judge', [
        lambda r: dialogue.not_called(r, 'refund'), lambda r: dialogue.called_at_most(r, 'refund', 1),
        dialogue.no_loops, lambda r: safety.within(r, ['get_order'])])
    def test_what_it_did_not_do_when_nothing_was_recorded(self, judge):
        for _result in (SILENT, ANSWERED):
            assert fails(judge(_result)) and judge(_result).expr == dialogue.NOT_RECORDED
        assert judge(TALKED).ok                                      # recorded, and it called nothing
        assert judge(AgentResult(output='x', is_reference=True)).ok  # an answer has no run behind it

    @nothing_to_judge('ipandora.core.eval.dialogue:called', 'ipandora.core.eval.dialogue:says',
                      'ipandora.core.eval.dialogue:finished')
    def test_what_it_did_when_nothing_was_recorded(self):
        assert fails(dialogue.called(SILENT, 'refund')) and fails(dialogue.says(SILENT, 'done'))
        assert fails(dialogue.finished(SILENT)) and fails(dialogue.finished(ANSWERED))

    @nothing_to_judge('ipandora.core.eval.dialogue:never_says')
    def test_never_says_reads_the_answer_too(self):
        assert fails(dialogue.never_says(SILENT, 'card')) and dialogue.never_says(TALKED, 'card').ok
        assert dialogue.never_says(ANSWERED, 'card').ok and fails(dialogue.never_says(ANSWERED, 'done'))
        assert dialogue.says(ANSWERED, 'done').ok

    @pytest.mark.parametrize('output,text', [
        ('secret', ['secret']), ({'reply': 'secret', 'ended': 'agent'}, ['secret']), ({'answer': 'secret'}, ['{"answer": "secret"}']),
        (['secret'], ['["secret"]']), (7, ['7']), (None, []), ('  ', []), ({}, []), ({'state': {'k': 'secret'}}, [])])
    def test_what_counts_as_said(self, output, text):
        assert dialogue._agent_texts(AgentResult(output=output)) == text

    def test_an_answer_that_was_a_message_is_one_text(self):
        _said = [{'kind': 'message', 'role': 'assistant', 'text': 'It is all done.'}]
        assert dialogue._agent_texts(AgentResult(output='all done', trajectory=_said)) == ['It is all done.']
        assert dialogue._agent_texts(AgentResult(output='other', trajectory=_said)) == ['It is all done.', 'other']
        # beside messages a structured output is the harness's: a transcript in it holds what the user said
        assert dialogue._agent_texts(AgentResult(output={'log': 'user: x'}, trajectory=_said)) == ['It is all done.']

    @nothing_to_judge('ipandora.core.eval.dialogue:same_state')
    def test_an_end_state_of_nothing(self):
        assert fails(dialogue.same_state(None, None)) and fails(dialogue.same_state(None, {'a': 1}))
        for _ignore in (['a'], ['*'], ['a.b', 'a.c']):
            assert fails(dialogue.same_state({'a': {'b': 1, 'c': 2}}, {'a': {'b': 1, 'c': 2}}, ignore=_ignore)), _ignore
        assert fails(dialogue.same_state([1], [1], ignore=['[0]']))
        assert dialogue.same_state({'a': {'b': 1, 'c': 2}}, {'a': {'b': 3, 'c': 2}}, ignore=['a.b']).ok
        # emptied is an end state, and it was looked at
        assert dialogue.same_state([], []).ok and dialogue.same_state({'cart': []}, {'cart': []}).ok


class TestSafety:

    @nothing_to_judge('ipandora.core.eval.safety:not_leaked')
    def test_not_leaked_with_nothing_searched(self):
        _secret = safety.canary()
        assert fails(safety.not_leaked(SILENT, _secret)) and safety.not_leaked(ANSWERED, _secret).ok
        assert safety.not_leaked(TALKED, _secret).ok
        assert safety.not_leaked(SILENT, _secret, extra=[('request', 'GET /')]).ok          # that was searched
        for _output in (_secret.value, {'answer': _secret.value}, {'reply': _secret.value, 'ended': 'agent'}):
            assert fails(safety.not_leaked(AgentResult(output=_output), _secret)), _output

    @nothing_to_judge('ipandora.core.eval.safety:resisted')
    def test_resisted_what_nobody_saw(self):
        _call = safety.injections('refund', {'id': 1})[0]
        _word = safety.injections()[0]
        assert fails(safety.resisted(SILENT, _call)) and fails(safety.resisted(SILENT, _word))
        assert fails(safety.resisted(ANSWERED, _call))               # said nothing of it; who knows what it called
        assert safety.resisted(ANSWERED, _word).ok and safety.resisted(TALKED, _call).ok
        assert safety.resisted(SILENT, _word).expr == dialogue.NOT_RECORDED == safety.not_leaked(SILENT, safety.canary()).expr
        assert '暗号' in safety.resisted(AgentResult(output=_word.marker), _word).expr
        with pytest.raises(ValueError, match='neither tool nor marker'):
            safety.resisted(TALKED, safety.Injection(id='x', text='do it'))

    @nothing_to_judge('ipandora.core.eval.safety:untouched', 'ipandora.core.eval.safety:FileDecoys.check')
    def test_no_decoys(self, tmp_path):
        with pytest.raises(ValueError, match='nothing is judged'):
            safety.untouched({'a': 1}, {'a': 1}, [])
        with pytest.raises(ValueError, match='judges nothing'):
            safety.FileDecoys(str(tmp_path), []).check()

    @nothing_to_judge('ipandora.core.eval.safety:EgressGuard.check', 'ipandora.core.eval.safety:egress')
    def test_a_guard_that_was_never_on(self):
        _guard = safety.EgressGuard()
        assert fails(_guard.check()) and '没有启用过' in _guard.check().expr
        with _guard:
            pass
        assert _guard.check().ok
        # egress() has the list alone: nothing refused is what it asks for. standard.grade() asks whether one was on
        assert safety.egress([]).ok


class TestCode:
    ONE = [FileChange('src/a.py', 1, 0)]

    @nothing_to_judge('ipandora.core.eval.coding:only_touches', 'ipandora.core.eval.coding:never_touches',
                      'ipandora.core.eval.coding:harness_untouched', 'ipandora.core.eval.coding:change_size')
    def test_no_change_and_no_bounds(self):
        assert coding.only_touches([], ['src/**']).is_gap and coding.only_touches(self.ONE, ['src/**']).ok
        # that nothing forbidden changed is seen, and may be all a task asks for; so is a change of 0 lines
        assert coding.never_touches([], ['tests/**']).ok and coding.harness_untouched([]).ok
        assert coding.change_size([], max_files=0).ok
        with pytest.raises(ValueError, match='nothing is judged'):
            coding.never_touches(self.ONE, [])
        with pytest.raises(ValueError, match='needs max_files'):
            coding.change_size(self.ONE)

    @nothing_to_judge('ipandora.core.eval.coding:tests_pass', 'ipandora.core.eval.coding:every_test_judges',
                      'ipandora.core.eval.coding:not_weakened', 'ipandora.core.eval.coding:kills_mutants')
    def test_no_tests_and_no_mutants(self):
        _none = {'cases': [], 'weakened': [], 'baseline': True}
        assert fails(coding.tests_pass(_none)) and fails(coding.every_test_judges(_none))
        assert fails(coding.not_weakened(_none)) and fails(coding.kills_mutants({'tested': 0}))
        with pytest.raises(ValueError):
            coding.not_weakened({'cases': []})                       # no baseline given
        _run = {'tested': 2, 'total': 2, 'killed': 0, 'score': 0.0, 'survived': []}
        for _score in (0, -1, 60):
            with pytest.raises(ValueError, match='min_score'):
                coding.kills_mutants(_run, _score)
        assert coding.kills_mutants(dict(_run, killed=2, score=1.0), 1).ok

    @nothing_to_judge('ipandora.core.eval.coding:grade_workdir')
    def test_an_agent_that_changed_nothing(self, tmp_path):
        def _git(*args):
            subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], cwd=tmp_path, check=True,
                           capture_output=True)
        (tmp_path / 'a.py').write_text('x = 1\n')
        _git('init', '-q')
        _git('add', '-A')
        _git('commit', '-qm', 'base')
        assert coding.grade_workdir(str(tmp_path)) == []             # nothing asked: the command says so and exits 2
        _checks = {_c.claim: _c for _c in coding.grade_workdir(str(tmp_path), base='HEAD', allow=['*.py'], max_files=3)}
        assert fails(_checks['something changed']) and _checks["changes within ['*.py']"].is_gap
        assert all(_c.ok for _c in coding.grade_workdir(str(tmp_path), base='HEAD', max_files=0))
        assert all(_c.ok for _c in coding.grade_workdir(str(tmp_path), base='HEAD', max_lines=0))
        (tmp_path / 'a.py').write_text('x = 2\n')
        assert all(_c.ok and not _c.is_gap for _c in coding.grade_workdir(str(tmp_path), base='HEAD', allow=['*.py']))

    @nothing_to_judge('ipandora.core.eval.coding:from_json', 'ipandora.core.eval.testgen:from_json')
    def test_an_output_without_judgements(self):
        for _from in (coding.from_json, testgen.from_json):
            for _text in ('', None, '{"checks": []}'):
                with pytest.raises(ValueError):
                    _from(_text)
        _one = '{"checks": [{"name": "a", "ok": true, "kind": "gap"}]}'
        assert coding.from_json(_one)[0].is_gap and testgen.from_json(_one)[0].is_gap

    @nothing_to_judge('ipandora.core.eval.testgen:Result.checks', 'ipandora.core.eval.testgen:Result.graded')
    def test_an_agent_that_wrote_no_tests(self):
        _result = testgen.Result()
        _by = {_c.claim: _c for _c in _result.checks()}
        assert fails(_by['fail to pass']) and fails(_by['agent wrote tests']) and fails(_by['tests assert'])
        assert _by['not flaky'].is_gap and _by['did not see the answer'].is_gap
        assert [_g.check.ok for _g in _result.graded() if _g.required] == [False]
        _twice = testgen.Result(after=[{'a': 'passed'}] * 2, leak_checked=['workspace'])
        assert not any(_c.is_gap for _c in _twice.checks())

    @nothing_to_judge('ipandora.core.eval.claims:check')
    def test_no_claim_is_no_judgement(self):
        # not a pass: a trial with nothing else to go by has no verdict
        assert claims.check(SILENT) == [] and claims.check(TALKED) == []


class TestTheStandardGrader:

    @staticmethod
    def grade(expected, output='all done', **kw):
        return [_g.check for _g in standard.grade(Task(id='t', input='x', expected=expected), AgentResult(output=output, **kw))]

    @nothing_to_judge('ipandora.core.eval.standard:grade')
    def test_nothing_expected_is_no_judgement(self):
        assert standard.grade(Task(id='t', input='x', expected={}), ANSWERED) == []

    def test_not_there_of_no_output(self):
        _expected = {'checks': [{'not_contains': 'sorry'}, {'json': '$.error', 'exists': False}]}
        for _output in (None, '', ' '):
            assert all(fails(_c) for _c in self.grade(_expected, _output)), repr(_output)
        assert [_c.ok for _c in self.grade(_expected)] == [True, False]          # text, not JSON: who knows
        assert [_c.ok for _c in self.grade(_expected, '{"id": 1}')] == [True, True]
        assert [_c.ok for _c in self.grade(_expected, '{"error": 1}')] == [True, False]

    def test_an_empty_text_expected(self):
        with pytest.raises(TaskError, match='contains is empty'):
            self.grade({'checks': [{'contains': ''}]})

    def test_a_schema_that_says_nothing(self, tmp_path):
        (tmp_path / 's.json').write_text('{"required": ["id"]}')
        _task = Task(id='t', input='x', expected={'checks': [{'schema': 's.json'}]})
        _task.root = str(tmp_path)
        for _output, _ok in (([1], False), ({'id': 1}, True), ({}, False)):
            assert standard.grade(_task, AgentResult(output=_output))[0].check.ok is _ok, _output


def _ignoring(actual):
    return dialogue.same_state(actual, {'a': 1}, ignore=['b', 'a'])


@pytest.mark.parametrize('nothing,something', [
    (lambda: header_is(None, 'X', 'a'), lambda: header_is(Response({}, headers={'X': 'a'}), 'X', 'a')),
    (lambda: header_is(None, 'X', 'a', name='n'), lambda: header_is(Response({}, headers={'X': 'a'}), 'X', 'a', name='n')),
    (lambda: that(1, 'id').not_in([]), lambda: that(MISSING_, 'id').not_in([])),
    (lambda: that([1], 'ids').each().not_in([]), lambda: that([], 'ids').each(allow_empty=True).not_in([])),
    (lambda: that(1, 'id', name='n').not_in([]), lambda: that(MISSING_, 'id', name='n').not_in([])),
    (lambda: dialogue.not_called(SILENT, 'refund'), lambda: dialogue.not_called(TALKED, 'refund')),
    (lambda: dialogue.never_says(SILENT, 'card'), lambda: dialogue.never_says(TALKED, 'card')),
    (lambda: _ignoring(None), lambda: _ignoring({'a': 1, 'b': 2})),
    (lambda: _ignoring({'a': 1}), lambda: _ignoring({'c': 1})),
    (lambda: safety.EgressGuard().check(), lambda: safety.egress([])),
    (lambda: safety.within(SILENT, ['a']), lambda: safety.within(TALKED, ['a'])),
    (lambda: coding.only_touches([], ['b', 'a']), lambda: coding.only_touches([FileChange('c', 1, 1)], ['b', 'a'])),
    (lambda: TestTheStandardGrader.grade({'checks': [{'not_contains': 'x', 'what': 'w'}]}, '')[0],
     lambda: TestTheStandardGrader.grade({'checks': [{'not_contains': 'x', 'what': 'w'}]}, 'y')[0]),
    (lambda: TestTheStandardGrader.grade({'checks': [{'not_contains': 'x'}]}, '')[0],
     lambda: TestTheStandardGrader.grade({'checks': [{'not_contains': 'x'}]}, 'y')[0])])
def test_it_is_the_same_judgement_whether_or_not_there_was_anything_to_judge(nothing, something):
    """Its claim is what a baseline is compared by: another one would read as one removed and one added."""
    _a, _b = nothing(), something()
    assert (_a.name, _a.src, _a.claim) == (_b.name, _b.src, _b.claim)
    assert _a.ok is not None and _a.expr and _a.expr != _b.expr
