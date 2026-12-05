# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_triage.py
@Time  : 2026-08-01
"""
import pytest

from ipandora.core.runner.result import CaseResult, RunResult
from ipandora.core.triage import (Category, Confidence, classify,
                                  failed_check_sources, has_analyzer,
                                  register_analyzer, triage)
from ipandora.core.triage import hooks


def case(nodeid='t.py::test_x', outcome='failed', message=''):
    return CaseResult(nodeid=nodeid, outcome=outcome, message=message)


def result_with(*cases):
    return RunResult(run_id='r', cases=list(cases))


ASSERT_FAILURE = (
    "AssertionError: Assertion failed (1/2 checks failed)\n"
    "\n"
    "  [FAIL] 请求成功 (2xx) (api) | status = 500\n"
    "\n"
    "  passed: data.name == 'alice'")

SCHEMA_FAILURE = (
    "AssertionError: Assertion failed (1/1 checks failed)\n"
    "\n"
    "  [FAIL] 响应符合 schema (schema) | at id: 'x' is not of type 'integer'")


class TestClassification:
    """
    The operational distinction that matters: is the system under test wrong,
    or is it our harness, our data, or the network. A suite that cannot
    separate those teaches people to ignore red builds.
    """

    def test_assertion_failure_is_a_defect(self):
        finding = classify('t::a', 'failed', ASSERT_FAILURE)
        assert finding.category == Category.DEFECT
        assert finding.blames_system_under_test

    def test_schema_only_failure_is_a_contract_change(self):
        finding = classify('t::a', 'failed', SCHEMA_FAILURE)
        assert finding.category == Category.CONTRACT
        assert finding.blames_system_under_test

    def test_mixed_sources_is_a_defect_not_a_contract_change(self):
        mixed = ASSERT_FAILURE + '\n  [FAIL] shape (schema) | bad'
        assert classify('t::a', 'failed', mixed).category == Category.DEFECT

    @pytest.mark.parametrize('marker', [
        'HttpTimeoutError', 'HttpConnectionError', 'ConnectTimeout', 'could not connect'])
    def test_transport_failure_is_environment(self, marker):
        finding = classify('t::a', 'failed', '{}: GET https://x timed out'.format(marker))
        assert finding.category == Category.ENVIRONMENT
        # nothing was tested, so this must not be reported as a product defect
        assert not finding.blames_system_under_test

    def test_skip_is_missing_data_not_a_defect(self):
        finding = classify('t::a', 'skipped', 'Precondition not met (1/1 checks failed)')
        assert finding.category == Category.DATA
        assert not finding.blames_system_under_test

    def test_setup_error_is_a_broken_harness(self):
        finding = classify('t::a', 'error', "fixture 'test_account' not found")
        assert finding.category == Category.HARNESS
        assert not finding.blames_system_under_test

    def test_plain_assertion_is_a_lower_confidence_defect(self):
        finding = classify('t::a', 'failed', 'AssertionError: assert 1 == 2')
        assert finding.category == Category.DEFECT
        assert finding.confidence == Confidence.MEDIUM

    def test_a_one_line_plain_assertion_is_one_too(self):
        # CR29: pytest writes "AssertionError:" only before an explanation of more than one line; the
        # simplest failed assert reads as the message below, and was "unknown, no recognisable sign"
        finding = classify('t::a', 'failed', 'assert (1 + 1) == 3')
        assert (finding.category, finding.confidence) == (Category.DEFECT, Confidence.MEDIUM)

    def test_what_pytest_writes_for_a_plain_assert(self, tmp_path):
        from ipandora.core.runner import run
        from ipandora.core.triage import triage
        (tmp_path / 'test_plain.py').write_text(
            'def test_one_line():\n    assert 1 + 1 == 3\n\n\n'
            'def test_with_a_message():\n    assert 1 + 1 == 3, "sum is wrong"\n', encoding='utf-8')
        _result = run(str(tmp_path), persist=False, quiet=True, baseline='')
        assert {_c.nodeid.split('::')[-1]: _c.message.splitlines()[0] for _c in _result.cases} == {
            'test_one_line': 'assert (1 + 1) == 3', 'test_with_a_message': 'AssertionError: sum is wrong'}
        assert {(_f.category, _f.confidence) for _f in triage(_result).findings} == {
            (Category.DEFECT, Confidence.MEDIUM)}

    def test_unrecognised_failure_is_not_guessed_at(self):
        finding = classify('t::a', 'failed', 'something entirely unexpected')
        assert finding.category == Category.UNKNOWN
        assert finding.confidence == Confidence.LOW

    def test_transport_beats_assertion_when_both_appear(self):
        # a timeout raised inside a test still means nothing was verified
        both = ASSERT_FAILURE + '\nHttpTimeoutError: timed out'
        assert classify('t::a', 'failed', both).category == Category.ENVIRONMENT

    def test_every_finding_says_what_to_do_next(self):
        for outcome, message in [('failed', ASSERT_FAILURE), ('skipped', 'x'),
                                 ('error', 'fixture missing'), ('failed', 'huh')]:
            assert classify('t::a', outcome, message).next_step

    def test_reason_is_evidence_not_a_restatement(self):
        finding = classify('t::a', 'failed', ASSERT_FAILURE)
        assert finding.category not in finding.reason


class TestCheckSourceExtraction:
    """The payoff from tagging checks with a source at assertion time."""

    def test_extracts_sources(self):
        assert failed_check_sources(ASSERT_FAILURE) == ['api']
        assert failed_check_sources(SCHEMA_FAILURE) == ['schema']

    def test_deduplicates_preserving_order(self):
        message = ('  [FAIL] a (derived) | x\n'
                   '  [FAIL] b (api) | y\n'
                   '  [FAIL] c (derived) | z')
        assert failed_check_sources(message) == ['derived', 'api']

    def test_ignores_passed_checks(self):
        # the "passed:" line must not contribute sources
        assert 'name' not in failed_check_sources(ASSERT_FAILURE)

    def test_empty_message(self):
        assert failed_check_sources('') == []


class TestReport:
    def test_counts_by_category(self):
        report = triage(result_with(
            case('t::a', 'failed', ASSERT_FAILURE),
            case('t::b', 'failed', SCHEMA_FAILURE),
            case('t::c', 'failed', 'HttpTimeoutError: timed out')))
        assert report.by_category == {Category.DEFECT: 1, Category.CONTRACT: 1,
                                      Category.ENVIRONMENT: 1}

    def test_separates_product_failures_from_our_own(self):
        report = triage(result_with(
            case('t::a', 'failed', ASSERT_FAILURE),
            case('t::b', 'failed', 'HttpConnectionError: refused'),
            case('t::c', 'error', 'fixture missing')))
        assert len(report.product_failures) == 1

    def test_skips_excluded_by_default(self):
        report = triage(result_with(case('t::a', 'skipped', 'no data')))
        assert report.findings == []

    def test_skips_included_on_request(self):
        report = triage(result_with(case('t::a', 'skipped', 'no data')),
                        include_skipped=True)
        assert len(report.findings) == 1

    def test_empty_run(self):
        assert triage(result_with()).headline() == 'nothing to triage'

    def test_serialisable(self):
        import json
        report = triage(result_with(case('t::a', 'failed', ASSERT_FAILURE)))
        json.dumps(report.to_dict(), ensure_ascii=False)

    def test_analysis_absent_unless_set(self):
        report = triage(result_with(case('t::a', 'failed', ASSERT_FAILURE)))
        assert 'analysis' not in report.to_dict()


class TestAnalyzerHookIsOptional:
    """
    core/ owns the slot; it must work with nothing in it. This is what
    `rm -rf ai/` leaves behind.
    """

    @pytest.fixture(autouse=True)
    def clean_hook(self):
        register_analyzer(None)
        yield
        register_analyzer(None)

    def test_no_analyzer_by_default(self):
        assert has_analyzer() is False
        assert hooks.analyze(triage(result_with()), result_with()) == ''

    def test_registered_analyzer_is_used(self):
        register_analyzer(lambda report, result: 'looks like one root cause')
        assert hooks.analyze(triage(result_with()), result_with()) == \
            'looks like one root cause'

    def test_analyzer_failure_does_not_propagate(self):
        # a model being unreachable must not change a test verdict
        def boom(report, result):
            raise RuntimeError('provider down')

        register_analyzer(boom)
        assert hooks.analyze(triage(result_with()), result_with()) == ''

    def test_analyzer_returning_none_is_tolerated(self):
        register_analyzer(lambda report, result: None)
        assert hooks.analyze(triage(result_with()), result_with()) == ''

    def test_can_be_cleared(self):
        register_analyzer(lambda report, result: 'x')
        register_analyzer(None)
        assert has_analyzer() is False


class TestWhatCR40Found:
    """
    A judgement that could not read what it judges -- the path is not in the response -- was "the
    value returned does not match", defect, high: there is no value (docs/design/reviews/40-CR40.md).
    """

    @staticmethod
    def message(*checks):
        from ipandora.core.assertion import assert_all
        try:
            assert_all(*checks)
        except AssertionError as exc:
            return 'E   AssertionError: {}'.format(exc)
        raise AssertionError('the checks held')

    @pytest.fixture
    def response(self):
        import requests
        _r = requests.Response()
        _r._content = b'{"data": {"fee": 50, "address": null, "items": [{"qty": 1}]}}'
        _r.status_code = 200
        return _r

    @pytest.mark.parametrize('path', ['data.no_such_field', 'data.fee.amount', 'data.items.qty', 'nothing'])
    def test_a_path_the_response_does_not_have_is_its_shape(self, response, path):
        from ipandora.core.assertion import field
        _f = classify('t::c', 'failed', self.message(field(response, path) == 1))
        assert (_f.category, _f.confidence) == (Category.CONTRACT, Confidence.MEDIUM)
        assert '判定读的 {} 在响应里读不到'.format(path) in _f.reason and '用例的字段路径写错了' in _f.reason

    def test_what_is_there_but_holds_something_else_is_a_value(self, response):
        # an empty or short list, a null on the way: the shape is there, the content is not
        from ipandora.core.assertion import field
        for _check in (field(response, 'data.items[3].qty') == 1, field(response, 'data.address.city') == 'x',
                       field(response, 'data.fee') == 0):
            assert classify('t::c', 'failed', self.message(_check)).category == Category.DEFECT

    def test_one_value_wrong_among_them_is_a_defect(self, response):
        from ipandora.core.assertion import field
        _f = classify('t::c', 'failed', self.message(field(response, 'data.no_such_field') == 1,
                                                      field(response, 'data.fee') == 0))
        assert _f.category == Category.DEFECT

    def test_several_unreadable_are_counted(self, response):
        from ipandora.core.assertion import field
        _f = classify('t::c', 'failed', self.message(field(response, 'a') == 1, field(response, 'b') == 2))
        assert _f.category == Category.CONTRACT and '共 2 条判定读不到' in _f.reason


class TestWhenTheCaseOpensTheConnectionItself:
    """
    A case that talks to a socket, urllib, a database or cache client, or httpx gets the standard
    library's or that client's own error. Only the framework's types and `ConnectionError` as a whole
    word were known: a refused connection was "unknown, low confidence" (docs/design/reviews/42-CR42.md).
    """

    @pytest.mark.parametrize('line', [
        'E   ConnectionRefusedError: [Errno 111] Connection refused',
        'E   ConnectionResetError: [Errno 104] Connection reset by peer',
        'E   ConnectionAbortedError: [WinError 10053] An established connection was aborted',
        'E   BrokenPipeError: [Errno 32] Broken pipe',
        'E   socket.gaierror: [Errno -2] Name or service not known',
        'E   httpx.ConnectError: [Errno 111] Connection refused',
    ])
    def test_is_the_environment(self, line):
        _finding = classify('t::a', 'failed', 'test_a.py:7: in test_a\n    client.get()\n' + line)
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.HIGH)
        assert line.split(':')[0].split('.')[-1].split()[-1] in _finding.reason

    def test_a_real_refused_connection(self, tmp_path):
        import socket
        from ipandora.core.runner import run
        with socket.socket() as _s:
            _s.bind(('127.0.0.1', 0))
            _port = _s.getsockname()[1]          # free, and nothing listens once closed
        (tmp_path / 'test_conn.py').write_text(
            'import socket\nimport urllib.request\n\n'
            'def test_socket():\n    socket.create_connection(("127.0.0.1", {p}), timeout=5)\n\n'
            'def test_urllib():\n    urllib.request.urlopen("http://127.0.0.1:{p}/", timeout=5)\n'.format(p=_port),
            encoding='utf-8')
        _findings = triage(run(str(tmp_path), persist=False, quiet=True, baseline='')).findings
        assert sorted((_f.nodeid.split('::')[-1], _f.category) for _f in _findings) == [
            ('test_socket', Category.ENVIRONMENT), ('test_urllib', Category.ENVIRONMENT)]

    def test_a_login_that_could_not_connect_is_not_a_wrong_password(self):
        _message = ("E   ipandora.core.auth.LoginFailed: ipandora: login failed for identity 'buyer': "
                    "ConnectionRefusedError: [Errno 111] Connection refused")
        assert classify('t::a', 'failed', _message).category == Category.ENVIRONMENT

    def test_a_shared_login_held_by_another_worker_is_still_not_a_connection(self):
        # TimeoutError stays out of the list: the framework raises it itself
        _message = ("E   ipandora.core.auth.LoginFailed: ipandora: login failed for identity 'buyer' (shared): "
                    "TimeoutError: another worker held the shared login for 30s")
        assert classify('t::a', 'failed', _message).category == Category.DATA

    @pytest.mark.parametrize('name', ['ConnectionResetError', 'ConnectionError', 'HttpTimeoutError'])
    def test_the_words_in_a_response_the_case_judged_are_not_raised(self, name):
        # ConnectionError and HttpTimeoutError too: a type named anywhere in every failed judgement was
        # taken for eventually() recording what each read raised
        _message = ("E   AssertionError: Assertion failed (1/1 checks failed)\n\n"
                    "  [FAIL] 下单成功 (api) | data.error = 'upstream {}' (expected None)".format(name))
        assert classify('t::a', 'failed', _message).category == Category.DEFECT

    def test_raised_after_a_judgement_failed_is_still_the_environment(self):
        # a judgement failed, then the next call could not connect: the raised error decides
        _message = ("E   AssertionError: Assertion failed (1/1 checks failed)\n\n  [FAIL] 状态 (api) | status = 503\n"
                    "During handling of the above exception, another exception occurred:\n"
                    "E   ConnectionRefusedError: [Errno 111] Connection refused")
        assert classify('t::a', 'failed', _message).category == Category.ENVIRONMENT

    @pytest.mark.parametrize('expr', [
        '10 s 内读了 5 次都不成立；读到的依次是：ConnectionRefusedError: [Errno 111] Connection refused',
        '2 s 内一条消息也没有收到；读取时 broker 没有应答（KafkaUnavailableError）：_TRANSPORT: refused',
    ])
    def test_a_judgement_that_names_the_error_as_the_framework_writes_it(self, expr):
        _message = "E   AssertionError: Assertion failed (1/1 checks failed)\n\n  [FAIL] 收到 (derived) | " + expr
        assert classify('t::a', 'failed', _message).category == Category.ENVIRONMENT

    def test_eventually_whose_every_read_was_refused(self):
        import socket
        from ipandora.core.assertion import assert_all, eventually, passed
        with socket.socket() as _s:
            _s.bind(('127.0.0.1', 0))
            _port = _s.getsockname()[1]

        def _probe():
            socket.create_connection(('127.0.0.1', _port), timeout=1).close()
            return passed('端口在听')
        try:
            assert_all(eventually(_probe, within=0.3, every=0.1))
        except AssertionError as exc:
            _message = 'E   AssertionError: {}'.format(exc)
        assert 'ConnectionRefusedError: ' in _message
        assert classify('t::a', 'failed', _message).category == Category.ENVIRONMENT


class TestWhatCR43Found:
    """
    eventually() kept the type and the message of what each read raised, not its chain: a client's
    own exception over a refused connection -- aiohttp, botocore -- left a wait whose every read could
    not connect triaged "the value returned does not match", a defect (docs/design/reviews/43-CR43.md).
    """

    class ClientError(Exception):
        """A client library's own exception, its name unknown to triage."""

    @staticmethod
    def waited(probe):
        from ipandora.core.assertion import assert_all, eventually
        try:
            assert_all(eventually(probe, within=0.2, every=0.1))
        except AssertionError as exc:
            return 'E   AssertionError: {}'.format(exc)
        raise AssertionError('the wait held')

    def test_the_connection_error_under_a_client_error_is_named(self):
        def _probe():
            raise self.ClientError('cannot connect to host') from ConnectionRefusedError(111, 'Connection refused')
        _message = self.waited(_probe)
        assert 'ClientError: cannot connect to host (ConnectionRefusedError)' in _message
        _finding = classify('t::a', 'failed', _message)
        assert _finding.category == Category.ENVIRONMENT and 'ConnectionRefusedError' in _finding.reason

    def test_an_implicit_context_counts_too(self):
        import socket

        def _probe():
            try:
                raise socket.gaierror(-2, 'Name or service not known')
            except OSError:
                raise self.ClientError('could not resolve')
        assert 'ClientError: could not resolve (gaierror)' in self.waited(_probe)

    def test_nothing_is_added_to_an_error_that_is_not_a_connection(self):
        def _probe():
            raise self.ClientError('bad payload') from ValueError('not json')
        _message = self.waited(_probe)
        assert 'ClientError: bad payload' in _message and '(ValueError)' not in _message
        assert classify('t::a', 'failed', _message).category != Category.ENVIRONMENT

    def test_a_connection_error_itself_is_not_named_twice(self):
        def _probe():
            raise ConnectionRefusedError(111, 'Connection refused')
        assert '(ConnectionRefusedError)' not in self.waited(_probe)

    def test_a_chain_that_loops_ends(self):
        from ipandora.core.assertion.wait import _connection_root
        _a, _b = self.ClientError('a'), self.ClientError('b')
        _a.__context__, _b.__context__ = _b, _a
        assert _connection_root(_a) == ''

    def test_the_reason_names_the_type_the_judgement_wrote(self):
        # "ConnectionError" is a substring of "EndpointConnectionError": the reason named it
        _message = ("E   AssertionError: Assertion failed (1/1 checks failed)\n\n  [FAIL] 最终成立：probe (derived) | "
                    "读到的依次是：EndpointConnectionError: Could not connect to the endpoint URL (ConnectionRefusedError)")
        assert '（ConnectionRefusedError）' in classify('t::a', 'failed', _message).reason

    @pytest.mark.parametrize('client', ['aiohttp', 'botocore'])
    def test_real_clients(self, client):
        import socket
        pytest.importorskip(client)
        with socket.socket() as _s:
            _s.bind(('127.0.0.1', 0))
            _url = 'http://127.0.0.1:{}/'.format(_s.getsockname()[1])

        def _probe():
            if client == 'aiohttp':
                import asyncio
                import aiohttp

                async def _get():
                    async with aiohttp.ClientSession() as _s:
                        await _s.get(_url)
                asyncio.run(_get())
            else:
                import boto3
                from botocore.config import Config
                boto3.client('s3', endpoint_url=_url, region_name='us-east-1', aws_access_key_id='x',
                             aws_secret_access_key='y',  # pragma: allowlist secret
                             config=Config(retries={'max_attempts': 1}, connect_timeout=1)).list_buckets()
        assert classify('t::a', 'failed', self.waited(_probe)).category == Category.ENVIRONMENT
