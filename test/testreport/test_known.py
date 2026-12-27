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
from ipandora.core.report.redact import MASK, forget_known, know, mask_known, redact, redact_login, redact_text


@pytest.fixture(autouse=True)
def nothing_known():
    forget_known()
    yield
    forget_known()


class TestWhatIsKnown:

    def test_every_value_of_a_credential(self):
        import requests
        _jar = requests.cookies.RequestsCookieJar()
        _jar.set('sid', 'cookie-value-1')
        auth._known(auth.Bearer('bearer-value-1', refresh='refresh-value-1'))
        auth._known(auth.ApiKey('apikey-value-1'))
        auth._known(auth.ApiKey('param-value-1', param='key'))
        auth._known(auth.Cookies(_jar))
        auth._known(auth.Cookies(sid='cookie-value-2'))
        auth._known(auth.Credential())
        auth._known(auth.ApiKey('key with spaces', header='X'))
        assert mask_known('key with spaces') == 'key ' + MASK      # what follows the scheme, spaces and all
        for _value in ('bearer-value-1', 'refresh-value-1', 'apikey-value-1', 'param-value-1', 'cookie-value-1',
                       'cookie-value-2'):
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

    def test_eight_characters_are_enough_and_seven_are_not(self):
        know('1234567', 'abcdefgh')
        assert redact({'x': 'a 1234567 b abcdefgh'}) == {'x': 'a 1234567 b ' + MASK}

    def test_a_long_value_without_a_break_is_one_and_the_rest_is_not(self):
        assert redact_login('{"a": "' + 'x' * 16 + '", "b" :  "' + 'y' * 15 + '", "c":"' + 'z' * 16 + '"}') == \
            '{"a": "' + MASK + '", "b" :  "' + 'y' * 15 + '", "c":"' + MASK + '"}'
