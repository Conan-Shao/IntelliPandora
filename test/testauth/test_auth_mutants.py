# -*- coding: utf-8 -*-
"""
@File  : test_auth_mutants.py
@Time  : 2026-12-27

core/auth.py, read exactly: when a credential is renewed, which login every
worker shares, which account a worker has, and what goes on a request. In one
process and without a server; test_auth.py and test_parallel_auth.py run the
same against one. Written with the transport mutation suite
(docs/design/decisions/35 §A3).
"""
import base64
import json
import os
import stat
import threading
from types import SimpleNamespace as NS

import pytest
import requests

from ipandora.core import auth
from ipandora.core.auth import Credential
from ipandora.core.runner.plugin import RESOURCE_TIMEOUT_VAR, ResourceLock, lock_path
from ipandora.core.schedule.session import SessionManager


class Clock:
    """The time module as auth.py uses it: `now` for both clocks, moved by sleep()."""

    def __init__(self, now=1000.0):
        self.now, self.slept = now, []

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, seconds):
        self.slept.append(seconds)
        assert len(self.slept) < 20, 'waiting for ever'
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    _clock = Clock()
    monkeypatch.setattr(auth, 'time', _clock)
    return _clock


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for _name in (auth.AUTH_DIR_VAR, 'PYTEST_XDIST_WORKER', 'PYTEST_XDIST_WORKER_COUNT', RESOURCE_TIMEOUT_VAR):
        monkeypatch.delenv(_name, raising=False)
    auth.reset()
    yield
    auth.reset()


@pytest.fixture
def shared(tmp_path, monkeypatch):
    """This process as a worker of a parallel run whose shared logins are in tmp_path."""
    monkeypatch.setenv(auth.AUTH_DIR_VAR, str(tmp_path))
    monkeypatch.setenv('PYTEST_XDIST_WORKER', 'gw0')
    monkeypatch.setenv(RESOURCE_TIMEOUT_VAR, '0')
    return str(tmp_path)


class Login(auth.Provider):
    """Tokens t1, t2, ...; `asked` is every login and refresh."""

    def __init__(self, expires_in=None, **more):
        self.expires_in, self.asked = expires_in, []
        for _k, _v in more.items():
            setattr(self, _k, _v)

    def _next(self):
        return auth.Bearer('t{}'.format(len(self.asked)), expires_in=self.expires_in)

    def login(self, name, session):
        self.asked.append(('login', name, session))
        return self._next()

    def refresh(self, name, credential, session):
        assert session is not None
        self.asked.append(('refresh', name, credential))
        return self._next()


def session():
    return NS(cookies=requests.cookies.RequestsCookieJar())


def token(entry):
    return entry[1].headers['Authorization'][len('Bearer '):]


class TestACredential:

    @pytest.mark.parametrize('lifetime, left, due', [
        (100, 20, True), (100, 20.5, False),        # a fifth of a short one
        (1000, 60, True), (1000, 60.5, False),      # a minute of a long one
        (0, 0, True), (100, -5, True)])
    def test_when_it_is_renewed(self, clock, lifetime, left, due):
        _c = Credential(issued_at=0.0, expires_at=float(lifetime))
        assert _c.due(now=lifetime - left) is due
        clock.now = lifetime - left
        assert _c.due() is due

    def test_one_that_expired_before_it_was_issued(self):
        assert Credential(issued_at=100.0, expires_at=50.0).due(now=40.0) is False
        assert Credential(issued_at=100.0, expires_at=50.0).due(now=50.0) is True

    def test_one_that_does_not_expire(self):
        assert Credential().due() is False and Credential(issued_at=0.0).due(now=1e12) is False

    @pytest.mark.parametrize('payload, exp', [
        ({'exp': 123}, 123.0), ({'exp': 1.5}, 1.5), ({'exp': '123'}, None), ({}, None), ([1], None)])
    def test_the_expiry_in_a_jwt(self, payload, exp):
        for _pad in ('', ' ', '  '):                        # every length of padding left off
            _text = base64.urlsafe_b64encode((json.dumps(payload) + _pad).encode()).decode().rstrip('=')
            assert auth._jwt_expiry('h.{}.s'.format(_text)) == exp

    @pytest.mark.parametrize('text', ['opaque', 'a.b', 'a.b.c.d', 'h.!!!.s', 'h.é.s'])
    def test_what_is_not_a_jwt(self, text):
        assert auth._jwt_expiry(text) is None

    def test_bearer(self, clock):
        _c = auth.Bearer('t', expires_in='10', refresh_token='r')
        assert (_c.headers, _c.expires_at, _c.issued_at, _c.data, _c.cookies, _c.params) == (
            {'Authorization': 'Bearer t'}, 1010.0, 1000.0, {'refresh_token': 'r'}, None, {})
        _jwt = 'h.{}.s'.format(base64.urlsafe_b64encode(b'{"exp": 77}').decode().rstrip('='))
        assert auth.Bearer(_jwt).expires_at == 77.0 and auth.Bearer(_jwt, expires_in=0).expires_at == 1000.0
        assert auth.Bearer('opaque').expires_at is None

    def test_an_api_key(self):
        assert auth.ApiKey('k').headers == {'X-Api-Key': 'k'} and auth.ApiKey('k').params == {}
        assert auth.ApiKey('k', header='X-Key').headers == {'X-Key': 'k'}
        assert (auth.ApiKey('k', param='key').headers, auth.ApiKey('k', param='key').params) == ({}, {'key': 'k'})

    def test_cookies(self, clock):
        _c = auth.Cookies(sid='1', expires_in=5)
        assert (_c.cookies, _c.expires_at, _c.issued_at) == ({'sid': '1'}, 1005.0, 1000.0)
        _jar = session().cookies
        assert auth.Cookies(_jar).cookies is _jar and auth.Cookies(_jar).expires_at is None
        assert auth.Cookies({}, sid='1').cookies == {}


class TestAProvider:

    def test_what_can_be_registered(self):
        class _P(auth.Provider):
            pass
        _instance = _P()
        assert auth.provider() is None
        assert auth.provider(_instance) is _instance and auth.provider() is _instance
        assert type(auth.provider(_P)) is _P
        assert auth.provider(lambda name, session: (name, session)).login('a', 'b') == ('a', 'b')
        with pytest.raises(TypeError, match=r'^auth.provider\(\) takes a Provider or a login\(name, session\) function$'):
            auth.provider('login')

    def test_the_defaults(self):
        _p = auth.Provider()
        with pytest.raises(NotImplementedError, match=r'^a provider must implement login\(name, session\)$'):
            _p.login('a', None)
        with pytest.raises(NotImplementedError):
            _p.web_login('a', None)
        assert _p.web_prepare('a', None, None) is None and _p.sign('a', None, None) is None
        assert _p.unauthenticated(NS(status_code=401)) and not _p.unauthenticated(NS(status_code=403))
        assert not _p.unauthenticated(object())
        assert _p.manages('buyer') and not _p.manages('default') and not _p.manages('anonymous')

    def test_refresh_logs_in_again(self):
        _asked = []
        _p = auth.provider(lambda name, session: _asked.append((name, session)) or 'new')
        assert _p.refresh('buyer', 'old', 's') == 'new' and _asked == [('buyer', 's')]

    @pytest.mark.parametrize('declared, shares', [
        (True, True), (False, False), ('buyer', True), ('buyers', False), (('buyer', 'x'), True), (['x'], False),
        (None, False)])
    def test_which_logins_are_shared(self, declared, shares):
        assert Login(single_session=declared).shares('buyer') is shares

    def test_the_accounts_of_an_identity(self):
        assert Login(accounts={'buyer': ('a', 'b')}).accounts_for('buyer') == ['a', 'b']
        assert Login(accounts={'buyer': None}).accounts_for('buyer') == []
        assert Login(accounts=None).accounts_for('buyer') == [] and Login().accounts_for('buyer') == []

    @pytest.mark.parametrize('url, logged_in', [
        ('http://h/login', False), ('http://h/login?next=/a', False), ('http://h/login-history', True),
        ('http://h/a?next=/login', True), ('', True), (None, True)])
    def test_the_login_page(self, url, logged_in):
        assert Login(login_url='/login').web_logged_in(NS(url=url)) is logged_in

    def test_the_login_page_at_the_root(self):
        assert Login(login_url='/').web_logged_in(NS(url='http://h')) is False
        assert Login().web_logged_in(NS(url='http://h/login')) is None

    def test_logging_in_with_a_page(self):
        class _P(auth.Provider):
            def web_login(self, name, page): pass
        assert _P().logs_in_with_page() and not auth.Provider().logs_in_with_page()

    def test_managed(self):
        assert not auth.managed('buyer')
        auth.provider(Login())
        assert auth.managed('buyer') and not auth.managed('anonymous') and not auth.managed()
        with auth.identity('buyer'):
            assert auth.managed() and not auth.managed('default')


class TestWho:

    def test_identities_nest_and_end(self):
        assert auth.current() == 'default' and auth.label() == ''
        with auth.identity('a') as _name:
            assert _name == 'a' == auth.current() == auth.label()
            with pytest.raises(ValueError):
                with auth.identity('b'):
                    assert auth.current() == 'b'
                    raise ValueError
            assert auth.current() == 'a'
        assert auth.current() == 'default'

    @pytest.mark.parametrize('name', ['', None, 5])
    def test_what_is_not_a_name(self, name):
        with pytest.raises(ValueError) as _e:
            with auth.identity(name):
                pass
        assert str(_e.value) == 'an identity is a non-empty name, got {!r}'.format(name)

    def test_a_thread_that_takes_one(self):
        _seen = []

        def _run():
            _seen.append(auth.logging_in())                 # nothing set on this thread yet
            _seen.append(auth.current())
            auth.adopt('buyer')
            _seen.append(auth.current())
            auth.adopt('default')
            _seen.extend([auth.current(), auth._stack()])
        _t = threading.Thread(target=_run)
        _t.start()
        _t.join()
        assert _seen == [False, 'default', 'buyer', 'default', []]

    def test_the_first_identity_of_a_thread(self):
        _seen = []

        def _run():
            with auth.identity('buyer'):
                _seen.append(auth.current())
        _t = threading.Thread(target=_run)
        _t.start()
        _t.join()
        assert _seen == ['buyer']

    def test_logging_in_nests_and_ends_with_an_error(self):
        assert auth.logging_in() is False
        with auth.logging_in_as():
            with pytest.raises(ValueError):
                with auth.logging_in_as():
                    raise ValueError
            assert auth.logging_in() is True
        assert auth.logging_in() is False

    def test_a_failed_login_says_which(self):
        assert str(auth.login_failed('a', ValueError('no'))) == "ipandora: login failed for identity 'a': ValueError: no"
        assert str(auth.login_failed('a', ValueError('no'), 'shared')) == (
            "ipandora: login failed for identity 'a' (shared): ValueError: no")

    def test_a_secret(self, monkeypatch):
        monkeypatch.setenv('A_KEY', 'v')
        monkeypatch.delenv('B_KEY', raising=False)
        assert auth.secret('A_KEY') == 'v' == auth.secret('A_KEY', 'other') and auth.secret('B_KEY', 'd') == 'd'
        with pytest.raises(LookupError) as _e:
            auth.secret('B_KEY')
        assert _e.value.args[0] == ("secret B_KEY is not set: export it, or set it in the CI job's secret variables")

    @pytest.mark.parametrize('value, seconds', [('', 300.0), ('7', 7.0), ('soon', 300.0)])
    def test_how_long_a_lock_is_waited_for(self, monkeypatch, value, seconds):
        monkeypatch.setenv(RESOURCE_TIMEOUT_VAR, value)
        assert auth._timeout() == seconds


class TestOneProcess:

    def test_one_login_until_it_is_due(self, clock):
        _p, _s = auth.provider(Login(expires_in=100)), session()
        _first = auth.credential('buyer', session=_s)
        assert _first[0] == 1 and token(_first) == 't1' and auth.credential('buyer', session=_s) is _first
        clock.now += 80
        _second = auth.credential('buyer', session=_s)
        assert _second[0] == 2 and token(_second) == 't2'
        assert _p.asked == [('login', 'buyer', _s), ('refresh', 'buyer', _first[1])]

    def test_whose(self):
        _p = auth.provider(Login())
        assert auth.credential() is None and auth.credential('anonymous') is None
        with auth.identity('buyer'):
            _own = SessionManager.getSession()
            auth.credential()
        assert _p.asked == [('login', 'buyer', _own)]       # no session given: the identity's own

    def test_a_rejected_one_is_renewed_once(self):
        _p = auth.provider(Login())
        _first = auth.credential('buyer', session=session())
        _second = auth.renew('buyer', 1, session())
        assert _second[0] == 2 and token(_second) == 't2' and _p.asked[1][:2] == ('refresh', 'buyer')
        assert _p.asked[1][2] is _first[1]
        assert auth.renew('buyer', 1, session()) is _second            # another thread had seen version 1
        assert auth.credential('buyer', session=session()) is _second and len(_p.asked) == 2

    def test_renewed_before_any_login(self):
        _p, _s = auth.provider(Login()), session()
        assert auth.renew('buyer', 1, _s)[0] == 1 and _p.asked == [('login', 'buyer', _s)]

    def test_forget_keeps_the_version(self):
        _p = auth.provider(Login())
        auth.BROWSER_STATES.update(buyer={}, seller={})
        auth.credential('buyer', session=session())
        auth.forget('buyer')
        auth.forget('nobody')
        assert auth.BROWSER_STATES == {'seller': {}}
        assert auth.credential('buyer', session=session())[0] == 2 and len(_p.asked) == 2

    def test_store(self):
        _p = auth.provider(Login())
        auth.store('buyer', auth.Bearer('mine'))
        assert auth.credential('buyer', session=session())[0] == 1 and _p.asked == []
        auth.store('buyer', auth.Bearer('mine2'))
        assert (auth.credential('buyer', session=session())[0],
                token(auth.credential('buyer', session=session()))) == (2, 'mine2')
        with pytest.raises(TypeError, match=r'^auth.store\(\) takes a Credential$'):
            auth.store('buyer', 'mine')

    def test_what_a_login_gives(self, clock):
        _s = session()
        _s.cookies.set('sid', '1')
        auth.provider(lambda name, session: None)
        _c = auth.credential('a', session=_s)[1]
        assert (_c.cookies.get('sid'), _c.issued_at, _c.expires_at) == ('1', 1000.0, None) and _c.cookies is not _s.cookies
        auth.provider(lambda name, session: auth.Bearer('t'))
        assert auth.credential('b', session=_s)[1].cookies.get('sid') == '1'       # a token and cookies
        assert auth.credential('c', session=session())[1].cookies is None
        auth.provider(lambda name, session: auth.Cookies(own='2'))
        assert auth.credential('d', session=_s)[1].cookies == {'own': '2'}

    def test_a_login_that_fails(self):
        def _login(name, session):
            assert auth.logging_in()
            raise ValueError('no')
        auth.provider(_login)
        with pytest.raises(auth.LoginFailed, match="^ipandora: login failed for identity 'a': ValueError: no$") as _e:
            auth.credential('a', session=session())
        assert isinstance(_e.value.__cause__, ValueError) and not auth.logging_in()
        auth.provider(lambda name, session: 'token')
        with pytest.raises(auth.LoginFailed) as _e:
            auth.credential('a', session=session())
        assert str(_e.value) == ("ipandora: login failed for identity 'a': the provider returned str, not a Credential")

    def test_one_lock_per_identity(self):
        assert auth._lock_for('a') is auth._lock_for('a') and auth._lock_for('a') is not auth._lock_for('b')


class TestSharedByEveryWorker:

    @pytest.fixture
    def provider(self, shared):
        return auth.provider(Login(single_session='buyer'))         # by name: asked for another, it is not shared

    def test_when_it_is(self, shared, monkeypatch, tmp_path):
        assert auth._shared_dir('buyer') == ''                                  # no provider
        auth.provider(Login(single_session='buyer', accounts={'pooled': ['a']}))
        assert auth._shared_dir('buyer') == shared and auth._shared_dir('seller') == ''
        auth.provider(Login(single_session=True, accounts={'pooled': ['a']}))
        assert auth._shared_dir('pooled') == '' and auth._shared_dir('seller') == shared
        monkeypatch.setenv(auth.AUTH_DIR_VAR, str(tmp_path / 'gone'))
        assert auth._shared_dir('buyer') == ''
        monkeypatch.setenv(auth.AUTH_DIR_VAR, shared)
        monkeypatch.delenv('PYTEST_XDIST_WORKER')
        assert auth._shared_dir('buyer') == ''
        monkeypatch.setenv('PYTEST_XDIST_WORKER', 'gw0')
        monkeypatch.delenv(auth.AUTH_DIR_VAR)
        assert auth._shared_dir('buyer') == ''

    def test_the_file(self, provider, shared):
        auth.credential('buyer', session=session())
        _path = auth._shared_path('buyer', shared) + '.json'
        assert os.path.dirname(_path) == shared and len(os.path.basename(_path)) == 16 + len('.json')
        assert auth._shared_path('seller', shared) != auth._shared_path('buyer', shared)
        assert stat.S_IMODE(os.stat(_path).st_mode) == 0o600        # a credential is in it
        assert sorted(os.listdir(shared)) == sorted(os.path.basename(_path)[:16] + _x for _x in ('.json', '.lock'))
        with pytest.raises(RuntimeError, match="^no shared login directory for 'buyer'$"):
            auth._shared_path('buyer', '')

    def test_what_is_in_it(self, shared):
        _jar = session().cookies
        _jar.set('sid', 'x', domain='a.example', path='/p', secure=True, expires=9999999999)
        _c = Credential(headers={'h': '1'}, cookies=_jar, params={'p': '2'}, expires_at=5.0, issued_at=1.0, data={'d': 3})
        auth._write_shared('buyer', shared, (7, _c))
        _version, _back = auth._read_shared('buyer', shared)
        assert _version == 7
        assert (_back.headers, _back.params, _back.expires_at, _back.issued_at, _back.data) == (
            {'h': '1'}, {'p': '2'}, 5.0, 1.0, {'d': 3})
        _k, = _back.cookies
        assert (_k.name, _k.value, _k.domain, _k.path, _k.secure, _k.expires) == (
            'sid', 'x', 'a.example', '/p', True, 9999999999)
        auth._write_shared('buyer', shared, (8, Credential(cookies={'a': 'b'})))
        assert auth._read_shared('buyer', shared)[1].cookies == {'a': 'b'}
        auth._write_shared('buyer', shared, (9, Credential(data={'when': NS(a=1)})))        # not JSON: as text
        assert auth._read_shared('buyer', shared)[1].data == {'when': str(NS(a=1))}

    def test_a_credential_written_by_less(self, clock):
        _c = auth._load({'cookies': [{'name': 'a', 'value': 'b'}]})
        assert (_c.headers, _c.params, _c.data, _c.expires_at, _c.issued_at) == ({}, {}, {}, None, 1000.0)
        assert [(_k.domain, _k.path, _k.secure, _k.expires) for _k in _c.cookies] == [('', '/', False, None)]
        assert auth._load({}).cookies is None

    @pytest.mark.parametrize('text', [None, '{', '{"version": 1}', '{"version": null, "credential": {}}', '[]'])
    def test_a_file_that_cannot_be_read_is_none(self, shared, text):
        if text is not None:
            with open(auth._shared_path('buyer', shared) + '.json', 'w', encoding='utf-8') as _f:
                _f.write(text)
        assert auth._read_shared('buyer', shared) is None

    def test_another_worker_takes_the_same_login(self, provider):
        _mine = auth.credential('buyer', session=session())
        auth._CACHE.clear()                                             # another worker
        _theirs = auth.credential('buyer', session=session())
        assert (_mine[0], _theirs[0], token(_theirs)) == (1, 1, 't1')
        assert [_a[:2] for _a in provider.asked] == [('login', 'buyer')]
        assert auth._CACHE['buyer'] is _theirs

    def test_the_one_rejected_is_renewed_and_a_newer_one_is_taken(self, provider):
        auth.credential('buyer', session=session())
        _new = auth.renew('buyer', 1, session())
        assert (_new[0], token(_new)) == (2, 't2') and provider.asked[1][0] == 'refresh'
        assert token((1, provider.asked[1][2])) == 't1'                 # from the one in the file
        auth._CACHE.clear()
        assert auth.renew('buyer', 1, session())[0] == 2 and len(provider.asked) == 2
        assert auth._CACHE['buyer'][0] == 2

    def test_one_that_is_due(self, shared, clock):
        _p = auth.provider(Login(single_session=True, expires_in=100))
        auth.credential('buyer', session=session())
        clock.now += 90
        assert auth.credential('buyer', session=session())[0] == 2 and len(_p.asked) == 2

    def test_a_forgotten_one_is_not_read_back(self, provider):
        auth.credential('buyer', session=session())
        auth.forget('buyer')
        assert auth.credential('buyer', session=session())[0] == 2
        auth._CACHE.clear()
        assert auth.credential('buyer', session=session())[0] == 2 and len(provider.asked) == 2

    def test_a_renewal_after_forget_does_not_leave_the_mark(self, provider):
        auth.credential('buyer', session=session())
        auth.forget('buyer')
        assert auth.renew('buyer', 1, session())[0] == 2 and auth._RENEW == {}

    def test_a_stored_one_is_everyones(self, provider, shared):
        auth.credential('buyer', session=session())
        auth.store('buyer', auth.Bearer('browser'))
        assert auth._CACHE['buyer'][0] == 2 and token(auth._CACHE['buyer']) == 'browser'
        auth._CACHE.clear()
        assert token(auth.credential('buyer', session=session())) == 'browser' and len(provider.asked) == 1

    def test_a_stored_one_before_any_login(self, provider, shared):
        auth.store('buyer', auth.Bearer('browser'))
        assert auth._read_shared('buyer', shared)[0] == 1

    @pytest.mark.parametrize('act', [
        lambda: auth.credential('buyer', session=session()), lambda: auth.store('buyer', auth.Bearer('x')),
        lambda: auth.renew('buyer', 0, session())], ids=['credential', 'store', 'renew'])
    def test_one_at_a_time_for_an_identity(self, provider, monkeypatch, act):
        _of = []
        _real = auth._lock_for
        monkeypatch.setattr(auth, '_lock_for', lambda name: _of.append(name) or _real(name))
        act()
        assert _of == ['buyer']

    def test_the_lock_is_waited_for_and_given_back(self, provider, shared, monkeypatch):
        _lock = ResourceLock(auth._shared_path('buyer', shared) + '.lock')
        assert _lock.acquire(0)
        try:
            with pytest.raises(auth.LoginFailed) as _e:
                auth.credential('buyer', session=session())
            assert str(_e.value) == ("ipandora: login failed for identity 'buyer' (shared): TimeoutError: "
                                     'another worker held the shared login for 0s')
            with pytest.raises(auth.LoginFailed) as _e:
                auth.store('buyer', auth.Bearer('x'))
            assert str(_e.value) == ("ipandora: login failed for identity 'buyer' (shared): TimeoutError: "
                                     'the shared login stayed locked')
        finally:
            _lock.release()
        auth.credential('buyer', session=session())
        auth.store('buyer', auth.Bearer('x'))
        assert _lock.acquire(0)                                         # neither kept it
        _lock.release()
        provider.refresh = lambda *a: 1 / 0
        with pytest.raises(auth.LoginFailed):
            auth.renew('buyer', 2, session())
        assert _lock.acquire(0)                                         # nor a login that failed
        _lock.release()


class TestAccounts:

    @pytest.fixture(autouse=True)
    def locks(self, clock, tmp_path, monkeypatch):
        """Lock files of its own; `clock`, so that no wait is a real one."""
        from ipandora.core.runner import plugin
        monkeypatch.setattr(plugin, 'lock_dir', lambda: str(tmp_path))

    def test_without_a_pool(self):
        assert auth.account('buyer') == 'buyer'
        with auth.identity('seller'):
            assert auth.account() == 'seller'

    def test_one_is_leased_and_kept(self):
        auth.provider(Login(accounts={'buyer': ['b1', 'b2']}))
        assert auth.account('buyer') == 'b1' == auth.account('buyer')
        _lock = ResourceLock(lock_path(auth.LEASE_PREFIX + 'b1'))
        assert not _lock.acquire(0)
        auth.reset()
        assert _lock.acquire(0)                             # given back when the run ends
        _lock.release()

    def test_one_that_is_taken_is_passed_over(self):
        auth.provider(Login(accounts={'buyer': ['b1', 'b2']}))
        _lock = ResourceLock(lock_path(auth.LEASE_PREFIX + 'b1'))
        assert _lock.acquire(0)
        try:
            assert auth.account('buyer') == 'b2'
        finally:
            _lock.release()

    def test_a_pool_smaller_than_the_run(self, monkeypatch):
        auth.provider(Login(accounts={'buyer': ['b1', 'b2']}))
        monkeypatch.setenv('PYTEST_XDIST_WORKER_COUNT', '3')
        with pytest.raises(auth.LoginFailed) as _e:
            auth.account('buyer')
        assert str(_e.value) == (
            "ipandora: login failed for identity 'buyer' (account pool): RuntimeError: the pool has 2 accounts and the "
            'run has 3 workers: each worker keeps its account for the whole run -- add accounts, or run with fewer workers')
        monkeypatch.setenv('PYTEST_XDIST_WORKER_COUNT', '2')
        assert auth.account('buyer') == 'b1'

    def test_all_taken_by_another_run(self, clock, monkeypatch):
        monkeypatch.setenv(RESOURCE_TIMEOUT_VAR, '0.25')
        auth.provider(Login(accounts={'buyer': ['b1']}))
        _lock = ResourceLock(lock_path(auth.LEASE_PREFIX + 'b1'))
        assert _lock.acquire(0)
        try:
            with pytest.raises(auth.LoginFailed) as _e:
                auth.account('buyer')
        finally:
            _lock.release()
        assert str(_e.value) == ("ipandora: login failed for identity 'buyer' (account pool): TimeoutError: all 1 accounts "
                                 'of the pool were taken by other workers or runs')
        assert clock.slept == [0.1, 0.1, 0.1]

    def test_two_threads_have_one_account(self, monkeypatch):
        """The other thread leased one between this one's look and its lock."""
        from ipandora.core.runner import plugin
        auth.provider(Login(accounts={'buyer': ['b1', 'b2']}))

        class _Lock(ResourceLock):
            released = []

            def acquire(self, timeout):
                auth._LEASES['buyer'] = ('b2', NS(release=lambda: None))
                return True

            def release(self):
                self.released.append(self.path)
        monkeypatch.setattr(plugin, 'ResourceLock', _Lock)
        assert auth.account('buyer') == 'b2' and _Lock.released == [lock_path(auth.LEASE_PREFIX + 'b1')]


class TestOnTheRequest:

    def _apply(self, credential, session=None, explicit=None, version=1, **kwargs):
        _p = auth.provider() or auth.provider(Login())
        _request = NS(kwargs=dict(kwargs), explicit_headers=explicit)
        return auth.apply(_request, session, (version, credential)), _request.kwargs

    def test_headers(self):
        assert self._apply(auth.Bearer('t')) == (True, {'headers': {'Authorization': 'Bearer t'}})
        assert self._apply(auth.Bearer('t'), headers={'Authorization': 'old', 'A': 'b'}) == (
            True, {'headers': {'Authorization': 'Bearer t', 'A': 'b'}})

    def test_one_the_case_wrote_is_left_alone(self):
        assert self._apply(auth.ApiKey('k', param='key'), explicit={'X-Other': '1'})[0] is True
        assert self._apply(Credential(headers={'X-Tenant': 'a', 'X-Key': 'b'}, params={'p': '1'}),
                           explicit={'x-tenant': 'mine'}) == (False, {})

    @pytest.mark.parametrize('given, sent', [
        (None, {'key': 'k', 'n': '1'}),
        ({'key': 'mine', 'a': '2'}, {'key': 'mine', 'n': '1', 'a': '2'}),
        ([('key', 'mine'), 'odd', ()], [('key', 'mine'), 'odd', (), ('n', '1')]),
        ((('a', '2'),), [('a', '2'), ('key', 'k'), ('n', '1')]),
        ('a=2', 'a=2&key=k&n=1'), (b'a=2', 'a=2&key=k&n=1'), ('', 'key=k&n=1')])
    def test_parameters_in_every_form(self, given, sent):
        assert self._apply(Credential(params={'key': 'k', 'n': '1'}), params=given)[1]['params'] == sent

    def test_cookies_once_per_login(self):
        _s, _c = requests.Session(), auth.Cookies(sid='1')
        self._apply(_c, _s)
        _s.cookies.set('sid', 'changed by the service')
        self._apply(_c, _s)
        assert _s.cookies.get('sid') == 'changed by the service'
        self._apply(_c, _s, version=2)
        assert _s.cookies.get('sid') == '1'
        self._apply(auth.Cookies(sid='3'), _s, version=2)               # another login of the same number
        assert _s.cookies.get('sid') == '3'

    def test_cookies_keep_their_domain(self):
        _jar = session().cookies
        _jar.set('sid', '1', domain='a.example', path='/p')
        _s = requests.Session()
        self._apply(auth.Cookies(_jar), _s)
        assert [(_c.domain, _c.path) for _c in _s.cookies] == [('a.example', '/p')]

    def test_cookies_a_jar_cannot_take_whole(self):
        class _Jar(dict):
            def update(self, other): raise TypeError

            def set(self, name, value): self[name] = value
        _s = NS(cookies=_Jar())
        self._apply(auth.Cookies(sid='1', b='2'), _s)
        assert dict(_s.cookies) == {'sid': '1', 'b': '2'}

    def test_cookies_without_a_session(self):
        _kwargs = self._apply(auth.Cookies(sid='1', b='2'), None, cookies={'b': 'mine'})[1]
        assert dict(_kwargs['cookies']) == {'sid': '1', 'b': 'mine'}
        assert dict(self._apply(auth.Cookies(sid='1'), None)[1]['cookies']) == {'sid': '1'}

    def test_it_is_signed_last(self):
        _seen = []
        auth.provider(Login(sign=lambda name, credential, request: _seen.append(
            (name, credential, dict(request.kwargs['headers']), dict(request.kwargs['params'])))))
        _c = Credential(headers={'a': '1'}, params={'b': '2'})
        with auth.identity('buyer'):
            self._apply(_c)
        assert _seen == [('buyer', _c, {'a': '1'}, {'b': '2'})]

    @pytest.mark.parametrize('kwargs, yes', [
        ({}, True), ({'data': 'x'}, True), ({'data': b'x'}, True), ({'data': {'a': 1}}, True), ({'data': [1]}, True),
        ({'data': (1,)}, True), ({'data': iter([1])}, False), ({'files': {'f': 1}}, False), ({'files': {}}, True),
        ({'files': {'f': 1}, 'data': 'x'}, False)])
    def test_what_can_be_sent_twice(self, kwargs, yes):
        assert auth.replayable(NS(kwargs=kwargs)) is yes

    @pytest.mark.parametrize('headers, yes', [
        ({'authorization': 'x'}, True), ({'X-API-Key': 'x'}, True), ({'Accept': 'x'}, False), (None, False)])
    def test_a_credential_of_the_cases_own(self, headers, yes):
        assert auth.written_by_case(NS(explicit_headers=headers)) is yes
        assert auth.written_by_case(NS()) is False


class TestReset:

    def test_nothing_is_left(self):
        with auth.identity('buyer'):
            SessionManager.getSession()
        auth.provider(Login())
        auth.credential('buyer', session=session())
        auth.BROWSER_STATES['buyer'], auth._RENEW['buyer'] = {}, 1
        _released = []
        auth._LEASES['buyer'] = ('b1', NS(release=lambda: _released.append(1)))
        auth.reset()
        assert auth.provider() is None and _released == [1]
        assert not (auth._CACHE or auth._LOCKS or auth.BROWSER_STATES or auth._LEASES or auth._RENEW)
        assert not [_k for _k in SessionManager._session_map if SessionManager.SEP in _k]
