# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_known.py
@Time  : 2026-12-27

Values known to be credentials -- a login obtained them -- masked by themselves, not by the name of
the field or their shape (decision 36 §A2). In a run: test/testauth/test_known_credentials.py.
"""
import pytest

from ipandora.core import auth
from ipandora.core.report.redact import (MASK, forget_known, know, know_if_secret, mask_known, redact, redact_login,
                                         redact_text)


@pytest.fixture(autouse=True)
def nothing_known():
    forget_known()
    yield
    forget_known()


class TestWhatIsKnown:

    def test_every_value_of_a_credential(self):
        import requests
        _jar = requests.cookies.RequestsCookieJar()
        _jar.set('sid', 'cookie-value-00001')
        auth._known(auth.Bearer('bearer-value-1', refresh_token='refresh-value-1'))
        auth._known(auth.ApiKey('apikey-value-1'))
        auth._known(auth.ApiKey('param-value-1', param='key'))
        auth._known(auth.Cookies(_jar))
        auth._known(auth.Cookies(sid='cookie-value-00002'))
        auth._known(auth.Credential())
        auth._known(auth.ApiKey('key with spaces', header='X'))
        assert mask_known('key with spaces') == MASK
        for _value in ('bearer-value-1', 'refresh-value-1', 'apikey-value-1', 'param-value-1',
                       'cookie-value-00001', 'cookie-value-00002'):
            assert mask_known('<{}>'.format(_value)) == '<{}>'.format(MASK), _value
        assert mask_known('Bearer') == 'Bearer'

    def test_a_secret_from_the_environment_and_not_a_short_one(self, monkeypatch):
        monkeypatch.setenv('SHOP_PASSWORD', 'open-sesame')
        assert auth.secret('SHOP_PASSWORD') == 'open-sesame' and auth.secret('NOT_SET', 'demo') == 'demo'
        assert redact_text('typed open-sesame in the demo') == 'typed {} in the demo'.format(MASK)
        auth.reset()                    # a run is over: nothing carries over to the next
        assert redact_text('typed open-sesame') == 'typed open-sesame'

    def test_the_longer_first_and_every_shape(self):
        know('zz-secret', 'aa-zz-secret-aa')            # by length, not by the alphabet
        assert mask_known('aa-zz-secret-aa zz-secret') == '{0} {0}'.format(MASK)
        know('abcdefgh', 'abcdefghijkl', None, 5, 'short')
        assert mask_known({'a': ['x abcdefghijkl', ('abcdefgh', 1)], 'b': None}) == {
            'a': ['x ' + MASK, (MASK, 1)], 'b': None}

    def test_what_a_login_answered(self):
        assert redact_login('{"error": "wrong_password_for_user_x"}') == '{"error": "' + MASK + '"}'
        assert redact_login(None) is None and redact_login('{"expires": 3600, "url": "http://x/yyyyyyyyyyyyyyyy"}') == \
            '{"expires": 3600, "url": "http://x/yyyyyyyyyyyyyyyy"}'

    def test_what_a_login_leaves_beside_it_is_not_one(self):
        # masked, `region == 'us-east-1'` read the same whatever region it was changed to (CR93)
        _plain = {'region': 'us-east-1', 'plan': 'enterprise-annual', 'lang': 'zh-Hans-CN-x-long', 'order': 'A-10023',
                  'since': '2026-12-27T08:00:00Z'}
        auth._known(auth.Cookies(dict(_plain, sid='9f8e7d6c5b4a39281706', csrf_token='short-one')))
        auth._known(auth.Credential(headers={'Authorization': 'Basic dXNlcjpwdw==', 'X-Tenant': 'enterprise-annual'},
                                    data={'refresh_token': 'refresh-1', 'owner': 'enterprise-annual'}))
        for _value in _plain.values():
            assert mask_known(_value) == _value
        for _value in ('9f8e7d6c5b4a39281706', 'short-one', 'dXNlcjpwdw==', 'refresh-1'):
            assert mask_known(_value) == MASK, _value

    @pytest.mark.parametrize('name', ['session', 'PHPSESSID', 'connect.sid', 'sid', '_app-SID', 'my_token'])
    def test_a_sessions_name_is_enough(self, name):
        know_if_secret(name, 'short-one')
        assert mask_known('short-one') == MASK

    @pytest.mark.parametrize('name', ['region', 'inside', 'sid_color', 'sides'])
    def test_another_name_is_not(self, name):
        know_if_secret(name, 'short-one')
        assert mask_known('short-one') == 'short-one'

    @pytest.mark.parametrize('value,random', [
        ('2f8a6bd27d9e4d0b', True), ('2f8a6bd2-7d9e-4d0b-9c1a-aa0011223344', True), ('xxxx.a1b2c3d4.yyyy', True),
        ('abc+def/0123456=', True), ('%2Fabcdefgh0123456', True), ('a1b2c3d4~zzzzzzz', True),
        ('2f8a6bd27d9e4d0', False),                                     # 15 characters
        ('user-20261227-0001', False), ('v1-a1b2c3d-a1b2c3d', False),   # no part of eight mixes the two
        ('abcdefghijklmnop', False), ('1234567890123456', False), ('a1b2c3d4 a1b2c3d4', False)])
    def test_without_a_name_it_has_to_look_like_one(self, value, random):
        know_if_secret('x', value)
        assert (mask_known(value) == MASK) is random

    def test_as_it_stands_in_a_url(self):
        know('to/ken+with=chars')
        for _form in ('to/ken+with=chars', 'to%2Fken%2Bwith%3Dchars', 'to/ken%2Bwith%3Dchars'):
            assert mask_known('http://x/?acc=' + _form) == 'http://x/?acc=' + MASK, _form
        know('two words')
        assert mask_known('two+words two%20words') == '{0} {0}'.format(MASK)

    def test_eight_characters_are_enough_and_seven_are_not(self):
        know('1234567', 'abcdefgh')
        assert redact({'x': 'a 1234567 b abcdefgh'}) == {'x': 'a 1234567 b ' + MASK}

    def test_a_long_value_without_a_break_is_one_and_the_rest_is_not(self):
        assert redact_login('{"a": "' + 'x' * 16 + '", "b" :  "' + 'y' * 15 + '", "c":"' + 'z' * 16 + '"}') == \
            '{"a": "' + MASK + '", "b" :  "' + 'y' * 15 + '", "c":"' + MASK + '"}'


class TestWhatAPageLoginLeft:

    def test_its_cookies_and_its_storage(self, monkeypatch):
        monkeypatch.setattr(auth, 'BROWSER_STATES', {})
        _state = {'cookies': [{'name': 'session_token', 'value': 'cookie-of-the-page'},
                              {'name': 'region', 'value': 'us-east-1'}],
                  'origins': [{'origin': 'http://x', 'localStorage': [
                      {'name': 'auth',
                       'value': '{"access_token": "inside-a-json", "locale": "en-GB-oxford"}'},  # pragma: allowlist secret
                      {'name': 'tokens', 'value': '[{"refresh_token": "inside-a-list"}]'},
                      {'name': 'token', 'value': '{not json at all'},
                      {'name': 'theme', 'value': 'dark-and-blue'}]},
                      {'origin': 'http://y'}]}
        auth.keep_browser_state('alice', _state)
        assert auth.BROWSER_STATES == {'alice': _state}
        for _value in ('cookie-of-the-page', 'inside-a-json', 'inside-a-list', '{not json at all'):
            assert mask_known(_value) == MASK, _value
        for _value in ('us-east-1', 'en-GB-oxford', 'dark-and-blue'):
            assert mask_known(_value) == _value

    def test_nothing_in_it_is_no_failure(self, monkeypatch):
        monkeypatch.setattr(auth, 'BROWSER_STATES', {})
        auth.keep_browser_state('bob', {})
        assert auth.BROWSER_STATES == {'bob': {}}
