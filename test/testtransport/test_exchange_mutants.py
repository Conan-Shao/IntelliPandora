# -*- coding: utf-8 -*-
"""
@File  : test_exchange_mutants.py
@Time  : 2026-12-27

core/protocol/http/model/data/responseobject.py, read exactly: what one HTTP
call leaves in the evidence, the log line and the step list, and the replay
after a rejection. No network: `option.obj` is a stand-in for the session.
Written with the transport mutation suite (docs/design/decisions/35 §A3).
"""
import logging
from types import SimpleNamespace as NS

import pytest
import requests

from ipandora.core import auth, tracing
from ipandora.core.evidence import recorder
from ipandora.core.protocol.http.model.data import responseobject as ro
from ipandora.core.protocol.http.model.data.responseobject import NiceRequest, PandoraRequest, ResponseObject
from ipandora.core.schedule.runtime import Runtime
from ipandora.utils.error import HttpConnectionError

URL = 'http://api.test/orders'


class Clock:
    """The time module, with perf_counter moving by `step` at each reading."""

    def __init__(self, step=0.25):
        self.now, self.step = 0.0, step

    def perf_counter(self):
        self.now += self.step
        return self.now


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    auth.reset()
    monkeypatch.setattr(ro, 'time', Clock())
    yield
    auth.reset()


@pytest.fixture
def case():
    recorder.begin('test_exchange_mutants::case')
    yield recorder.current()
    recorder.end('test_exchange_mutants::case')


def answer(status=200, body='{"id": 1}', **more):
    _r = NS(status_code=status, reason='OK', headers={'X-Served-By': 'a1'}, text=body, content=body.encode(),
            request=NS(url=URL + '?q=1', headers={'Accept': '*/*'}, body=b'{"n": 1}'))
    for _k, _v in more.items():
        setattr(_r, _k, _v)
    return _r


def request(*answers, method='post', log=False, no_log=False, params=None, cookies=False, **kwargs):
    """A RequestObject as the api classes make it, whose session gives `answers` in turn."""
    _left, _sent = list(answers), []

    def _send(*args, **kw):
        _sent.append((args, {_k: dict(_v) if isinstance(_v, dict) else _v for _k, _v in kw.items()}))
        _next = _left.pop(0)
        if isinstance(_next, BaseException):
            raise _next
        return _next
    _session = NS(**{method: _send})
    if cookies:
        _session.cookies = requests.cookies.RequestsCookieJar()
    return NS(method=method, url=URL, args=(URL,), kwargs=dict({'headers': {}}, **kwargs), explicit_headers={},
              option=NS(obj=_session, log=log, params=params), mark=NS(no_log=no_log), sent=_sent)


def entry(case, n=0):
    return {_k: _v for _k, _v in case.exchanges[n].items() if _v not in ('', None, {}, 0)}


class TestWhatACallLeaves:

    def test_every_field(self, case):
        _r = NiceRequest(request(answer()))
        assert entry(case) == {
            'method': 'POST', 'url': URL + '?q=1', 'status': 200, 'reason': 'OK', 'ms': 250.0,
            'request_headers': {'Accept': '*/*'}, 'request_body': '{\n  "n": 1\n}',
            'response_headers': {'X-Served-By': 'a1'}, 'response_body': '{\n  "id": 1\n}'}
        assert len(case.exchanges) == 1 and _r.total_time == 0.25
        assert _r.request_object.sent == [((URL,), {'headers': {}})]

    def test_a_response_that_says_less(self, case):
        """An answer a plugin or a stand-in made: no request, no reason, no headers."""
        NiceRequest(request(answer(request=None, reason=None, headers=None)))
        assert entry(case) == {'method': 'POST', 'url': URL, 'status': 200, 'ms': 250.0,
                               'response_body': '{\n  "id": 1\n}'}
        NiceRequest(request(answer(request=NS(url='', headers=None))))
        assert (entry(case, 1)['url'], case.exchanges[1]['request_body']) == (URL, None)
        _bare = answer()
        del _bare.reason, _bare.request
        NiceRequest(request(_bare))
        assert (entry(case, 2)['url'], case.exchanges[2]['reason']) == (URL, '')

    def test_the_time_in_ms_to_one_decimal(self, case, monkeypatch):
        monkeypatch.setattr(ro, 'time', Clock(step=0.0123456))
        NiceRequest(request(answer()))
        with pytest.raises(ValueError):
            NiceRequest(request(ValueError('x')))
        assert [_e['ms'] for _e in case.exchanges] == [12.3, 12.3]

    def test_who_sent_it(self, case):
        with auth.identity('buyer'):
            NiceRequest(request(answer()))
            with auth.logging_in_as():
                NiceRequest(request(answer()))
        assert [(_e['identity'], _e['role']) for _e in case.exchanges] == [('buyer', ''), ('buyer', 'login')]

    @pytest.mark.parametrize('body, text', [
        (None, None), ('a', 'a'), ('é'.encode(), 'é'), (b'\xff\xfe\x00', '<3 bytes>'), (5, '5')])
    def test_a_body_as_text(self, body, text):
        assert ro._as_text(body) == text

    def test_a_response_that_cannot_be_described_is_still_returned(self, case):
        class _Odd:
            status_code, content = 200, b'x'

            @property
            def text(self):
                raise RuntimeError('cannot decode')
        assert NiceRequest(request(_Odd())).response.content == b'x'
        assert case.exchanges == []


class TestACallThatDied:

    def test_every_field(self, case):
        _exc = requests.exceptions.ConnectionError('refused')
        _req = request(_exc, headers={'traceparent': '00-' + 'ab' * 16 + '-' + 'cd' * 8 + '-01'})
        with auth.identity('buyer'), pytest.raises(HttpConnectionError) as _e:
            NiceRequest(_req)
        assert entry(case) == {'method': 'POST', 'url': URL, 'ms': 250.0, 'error': 'ConnectionError: refused',
                               'identity': 'buyer', 'trace_id': 'ab' * 16,
                               'request_headers': {'traceparent': _req.kwargs['headers']['traceparent']}}
        assert _e.value.__cause__ is _exc
        assert (_e.value.url, _e.value.method, _e.value.elapsed) == (URL, 'POST', 0.25)

    def test_what_was_sent(self, case):
        """The report of a request that timed out had neither its headers nor its body (CR88)."""
        _sent = requests.Request('POST', URL, params={'q': 1}, json={'n': 1}, headers={'A': 'b'}).prepare()
        with pytest.raises(HttpConnectionError):
            NiceRequest(request(requests.exceptions.ConnectionError('refused', request=_sent), headers={'A': 'raw'}))
        _e = entry(case)
        assert (_e['url'], _e['request_body'], _e['request_headers']['A'], _e['request_headers']['Content-Type']) == (
            URL + '?q=1', '{\n  "n": 1\n}', 'b', 'application/json')

    def test_an_error_that_is_not_the_transports_is_raised_as_it_is(self, case):
        _exc = ValueError('a bad argument')
        with auth.logging_in_as(), pytest.raises(ValueError) as _e:
            NiceRequest(request(_exc))
        assert _e.value is _exc and entry(case)['error'] == 'ValueError: a bad argument'
        assert entry(case)['role'] == 'login'

    def test_a_record_that_fails_does_not_hide_the_error(self, case):
        _req = request(requests.exceptions.ConnectionError('refused'))
        _req.kwargs['headers'] = 5                          # not headers at all
        with pytest.raises(HttpConnectionError):
            NiceRequest(_req)


class Login(auth.Provider):
    def __init__(self, **more):
        self.logins, self.asked = 0, []
        for _k, _v in more.items():
            setattr(self, _k, _v)

    def login(self, name, session):
        self.logins += 1
        self.asked.append((name, session))
        return auth.Bearer('t{}'.format(self.logins))


class TestReplay:

    def test_both_attempts(self, case):
        _provider = auth.provider(Login())
        _req = request(answer(401, 'who?'), answer(200, 'yes'))
        with auth.identity('buyer'):
            _r = NiceRequest(_req)
        assert [_n for _n, _ in _provider.asked] == ['buyer', 'buyer'] and _r.response.text == 'yes'
        assert [_kw['headers']['Authorization'] for _, _kw in _req.sent] == ['Bearer t1', 'Bearer t2']
        assert [(_e['status'], _e['role'], _e['ms'], _e['response_body']) for _e in case.exchanges] == [
            (401, '', 250.0, 'who?'), (200, 'replayed', 250.0, 'yes')]
        assert _r.total_time == 0.25                        # of the one that counts, not both

    def test_once_only(self, case):
        auth.provider(Login())
        with auth.identity('buyer'):
            assert NiceRequest(request(answer(401), answer(401))).response.status_code == 401
        assert len(case.exchanges) == 2

    @pytest.mark.parametrize('why', ['off', 'answered', 'file', 'own header', 'default'])
    def test_not_replayed(self, case, why):
        _provider = auth.provider(Login(refresh_on_401=why != 'off'))
        _req = request(answer(403 if why == 'answered' else 401), **({'files': {'f': 1}} if why == 'file' else {}))
        if why == 'own header':
            _req.explicit_headers = {'Authorization': 'Bearer old'}
        with auth.identity('default' if why == 'default' else 'buyer'):
            NiceRequest(_req)
        assert len(_req.sent) == 1 and len(case.exchanges) == 1
        assert _provider.logins == (0 if why in ('own header', 'default') else 1)

    def test_a_request_of_the_login_is_not_authenticated(self, case):
        _provider = auth.provider(Login())
        with auth.identity('buyer'), auth.logging_in_as():
            NiceRequest(request(answer(401)))
        assert _provider.logins == 0

    def test_the_second_attempt_has_a_span_of_its_own_in_the_same_trace(self, case, monkeypatch):
        monkeypatch.setattr(tracing, 'enabled', lambda: True)
        _signed = []
        auth.provider(Login(sign=lambda name, cred, req: _signed.append(dict(req.kwargs['headers']).get('traceparent'))))
        _req = request(answer(401), answer())
        with auth.identity('buyer'):
            NiceRequest(_req)
        _sent = [_kw['headers']['traceparent'] for _, _kw in _req.sent]
        assert _signed == _sent                             # sign() saw what went out
        assert _sent[0].split('-')[1] == _sent[1].split('-')[1] and _sent[0] != _sent[1]

    def test_without_a_session(self, case):
        """
        HttpModel sends through the `requests` module: its `cookies`, a submodule, passed for the
        session's jar, and any identity was a TypeError. The cookies go on the request itself.
        """
        auth.provider(lambda name, session: auth.Cookies(sid=name, a='1'))
        _req = request(answer(401), answer(), cookies=False)
        _req.option.obj.cookies = requests.cookies
        _req.kwargs['cookies'] = {'a': '2'}
        with auth.identity('buyer'):
            assert NiceRequest(_req).response.status_code == 200
        assert [dict(_kw['cookies']) for _, _kw in _req.sent] == [{'sid': 'buyer', 'a': '2'}] * 2

    def test_the_session_of_the_request_logs_in_and_carries_the_cookies(self, case):
        _asked = []

        def _login(name, session):
            _asked.append(session)
            return auth.Cookies(sid='{}-{}'.format(name, len(_asked)))
        auth.provider(_login)
        _req = request(answer(401), answer(), cookies=True)
        with auth.identity('buyer'):
            NiceRequest(_req)
        assert _asked[0] is _asked[1] is _req.option.obj
        assert _req.option.obj.cookies.get('sid') == 'buyer-2'
        assert all('cookies' not in _kw for _, _kw in _req.sent)


class TestTheLogLine:

    def _lines(self, caplog, req):
        with caplog.at_level(logging.INFO, logger='ipandora.http'):
            NiceRequest(req)
        return [_r.getMessage() for _r in caplog.records if _r.name == 'ipandora.http']

    def test_one_redacted_line(self, caplog):
        _a = answer(body='x' * 3000)
        _a.request.headers['Authorization'] = 'Bearer secret-token'
        _line, = self._lines(caplog, request(_a, log=True, json={'n': 1}))
        assert _line.startswith('POST {} -> 200 '.format(URL)) and "'json': {'n': 1}" in _line
        assert "'headers': {'Accept': '*/*', 'Authorization'" in _line and 'secret-token' not in _line
        assert _line.endswith(' | response ' + 'x' * 2000)

    def test_when_it_is_not_written(self, caplog, monkeypatch):
        assert self._lines(caplog, request(answer(), log=False)) == []
        assert self._lines(caplog, request(answer(), log=True, no_log=True)) == []
        monkeypatch.setitem(Runtime.settings, 'no_log', True)
        assert self._lines(caplog, request(answer(), log=True)) == []


class _Case:
    def __init__(self, steps):
        self.__dict__['kept'] = steps

    def __setattr__(self, name, value):
        assert name == 'steps'
        self.kept.append(value)


class TestSteps:

    def test_the_step_list_when_asked_for(self, monkeypatch):
        _steps = []
        monkeypatch.setattr(ro, 'Runtime', NS(Option=NS(report_detail=lambda: _steps == [], no_log=False), Case=_Case(_steps)))
        NiceRequest(request(answer(), params={'q': 1}))
        assert _steps == [[URL + '?q=1', {'Accept': '*/*'}, {'q': 1}, '{"id": 1}']]
        NiceRequest(request(answer()))
        assert len(_steps) == 1


class TestWhatIsReturned:

    def test_build(self):
        _r = NiceRequest(request(answer()))
        _h = _r.build()
        assert _h.data == {'id': 1} and _h.response is _r.response

    def test_plugins_are_given_the_response(self, monkeypatch):
        from ipandora.core.plugin.pluginmanager import PluginManager
        _seen = []
        monkeypatch.setattr(PluginManager, 'run', lambda *a, **k: _seen.append((a, k)))
        _req = request(answer())
        _r = NiceRequest(_req)
        assert _r.build().data == {'id': 1} and len(_seen) == 1
        assert _r.handle() == b'{"id": 1}'
        (_name,), _kw = _seen[0]
        _o = _kw['response']
        assert _name == 'response' and _o.response is _r.response and _o.request is _req
        assert _o.mark is _req.mark and _o.total_time == 0.25

    def test_the_response_object(self):
        _a = answer()
        _o = ResponseObject(_a)
        assert (_o.content, _o.total_time, _o.mark, _o.request) == (b'{"id": 1}', 0, None, None)
        assert ResponseObject(_a, content=b'other').content == b'other'

    def test_a_kind_of_request_that_is_not_authenticated(self):
        _provider = auth.provider(Login())

        class _Raw(PandoraRequest):
            def build(self): return self.response

            def log(self): pass

            def set_step(self): pass
        with auth.identity('buyer'):
            _r = _Raw(request(answer(401)))
        assert _provider.logins == 0 and _r.build().status_code == 401


class TestWhatTheBodyIsSaidToBe:
    """`data=` a mapping went out as JSON by its header and a form by its body: a login form arrived empty (36 §A2)."""

    @pytest.mark.parametrize('kwargs, expected', [
        ({'data': {'user': 'a'}}, None), ({'data': [('user', 'a')]}, None),
        ({'data': '{"user": "a"}'}, 'application/json'), ({'data': b'{}'}, 'application/json'),
        ({'json': {'user': 'a'}}, 'application/json'), ({'json': {}, 'data': None}, 'application/json'),
        ({}, 'application/json'), ({'data': {}}, 'application/json'),
        ({'data': {'user': 'a'}, 'headers': {'Content-Type': 'text/x'}}, 'text/x'),
        ({'files': {'f': b'x'}, 'data': {'user': 'a'}}, None)])
    def test_only_a_form_is_left_to_requests(self, kwargs, expected):
        from ipandora.core.protocol.http.model.data.requestobject import RequestObject
        _object = RequestObject.__new__(RequestObject)
        _object.kwargs, _object._option = dict(kwargs), NS(header={})
        _object.handleHeaders()
        assert _object.kwargs['headers'].get('content-type') == expected
