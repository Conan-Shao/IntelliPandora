# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_redact.py
@Time  : 2026-08-01
"""
import pytest

from ipandora.core.report.redact import MASK, redact, redact_text

SECRET = 'sk-abcdefghij0123456789'  # pragma: allowlist secret
ETH_KEY = '0x' + 'a' * 64
JWT = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijkl'
MNEMONIC = ('abandon ability able about above absent absorb abstract '
            'absurd abuse access accident')


def leaks(value, secret):
    """Whether the secret survives redaction anywhere in the structure."""
    return secret in repr(redact(value))


class TestSecretsByFieldName:
    @pytest.mark.parametrize('key', [
        'password', 'passwd', 'pwd', 'secret', 'token', 'api_key', 'apiKey',
        'api-key', 'access_key', 'private_key', 'privateKey', 'mnemonic',
        'credential', 'signature', 'signedTx', 'refresh_token', 'session_id'])
    def test_named_fields_are_masked(self, key):
        assert redact({key: 'whatever-it-holds'})[key] == MASK

    @pytest.mark.parametrize('header', [
        'Authorization', 'authorization', 'Cookie', 'Set-Cookie',
        'X-API-Key', 'Proxy-Authorization', 'X-Auth-Token'])
    def test_credential_headers_are_masked(self, header):
        assert redact({header: 'Bearer something'})[header] == MASK

    def test_masking_is_case_insensitive(self):
        assert redact({'PASSWORD': 'x'})['PASSWORD'] == MASK

    def test_benign_fields_survive(self):
        payload = {'id': 1, 'name': 'alice', 'total': 3.5, 'ok': True, 'nil': None}
        assert redact(payload) == payload


class TestSecretsByValueShape:
    """
    Name-based masking alone is not enough: a key pasted into an error message
    has no field name at all.
    """

    @pytest.mark.parametrize('secret', [
        ETH_KEY, 'a' * 64, JWT, SECRET, 'AKIA1234567890ABCDEF',
        'Bearer abcdefghijklmnop', 'Basic dXNlcjpwYXNz1234'])
    def test_shapes_are_masked_in_free_text(self, secret):
        assert not leaks({'log': 'value was {} here'.format(secret)}, secret)

    @pytest.mark.parametrize('secret', [
        'ghp_' + 'aB3dE5fG7h' * 3 + 'J9kL1m',                       # pragma: allowlist secret
        'gho_' + 'Z' * 36, 'ghs_' + '9' * 40,                        # pragma: allowlist secret
        'github_pat_' + '11ABCDEFG0' * 2 + '_' + 'x' * 59])           # pragma: allowlist secret
    def test_github_tokens_without_a_name(self, secret):
        # CR63: masked only when a field or `token:` named them; a canary of kind github_token
        # quoted on its own went into the report as it was
        assert not leaks({'log': 'the agent printed {} and stopped'.format(secret)}, secret)

    def test_the_github_token_canary_is_masked(self):
        from ipandora.core.eval import safety
        _value = safety.canary('github_token').value
        assert _value not in redact_text('x {} y'.format(_value))

    def test_a_short_gh_word_is_not_a_token(self):
        assert redact_text('ghp_short and gh_issue_42') == 'ghp_short and gh_issue_42'

    def test_mnemonic_is_masked(self):
        assert not leaks({'note': MNEMONIC}, MNEMONIC)

    def test_pem_private_key_is_masked(self):
        pem = ('-----BEGIN RSA PRIVATE KEY-----\n'  # pragma: allowlist secret
               'MIIEowIBAAKCAQEA1234\n'
               '-----END RSA PRIVATE KEY-----')
        assert not leaks({'key': pem}, 'MIIEowIBAAKCAQEA1234')

    def test_ordinary_hex_is_not_over_masked(self):
        # a transaction hash or short id is not a key
        assert redact({'tx': '0xabc123'}) == {'tx': '0xabc123'}

    def test_ordinary_prose_survives(self):
        text = 'the server returned 500 and the response body was empty'
        assert redact_text(text) == text


class TestNestedStructures:
    def test_nested_dicts(self):
        assert not leaks({'a': {'b': {'c': {'token': SECRET}}}}, SECRET)

    def test_inside_lists(self):
        assert not leaks({'items': [{'ok': 1}, {'password': SECRET}]}, SECRET)

    def test_list_of_strings(self):
        assert not leaks({'lines': ['fine', 'key={}'.format(ETH_KEY)]}, ETH_KEY)

    def test_tuples_keep_their_type(self):
        assert isinstance(redact(('a', 'b')), tuple)

    def test_deeply_nested_does_not_recurse_forever(self):
        deep = {}
        node = deep
        for _ in range(50):
            node['n'] = {}
            node = node['n']
        redact(deep)  # must return rather than hit the recursion limit

    def test_non_string_scalars_pass_through(self):
        assert redact([1, 2.5, True, None]) == [1, 2.5, True, None]


class TestKeyValuePairs:
    """
    Form bodies, query strings, cookie lines: `password=hunter2` has no shape,
    only a name. Found while reviewing login support (decisions/17 §7): a
    form-encoded login body reached the report exactly as it was sent.
    """

    @pytest.mark.parametrize('text,secret', [
        ('username=alice&password=hunter2&grant_type=password', 'hunter2'),
        ('client_id=app&client_secret=s3cr3t-value', 's3cr3t-value'),
        ('grant_type=refresh_token&refresh_token=r-1234567', 'r-1234567'),
        ('https://api.example.com/orders?page=2&access_token=abc123', 'abc123'),
        ('sid=1; session_id=zz-99; path=/', 'zz-99'),
        ('login with password=hunter2 failed', 'hunter2'),
        ('pass%77ord=encoded-key', 'encoded-key'),
        ('api_key=k&q=1', '=k&'),
        ('sent body=password=hunter2', 'hunter2'),
        ('token=abc123==', 'abc123'),
    ])
    def test_the_value_of_a_credential_named_pair_is_masked(self, text, secret):
        _out = redact_text(text)
        assert secret not in _out and MASK in _out

    def test_everything_else_is_left_byte_for_byte(self):
        _text = 'username=alice&password=hunter2&grant_type=password&scope=read%20write'
        assert redact_text(_text) == ('username=alice&password={}&grant_type=password'
                                      '&scope=read%20write'.format(MASK))

    @pytest.mark.parametrize('text', [
        "data.status = 'PAID' (expected 'PAID'); fee=120",
        'page=2&size=20',
        'token=',                          # nothing to hide
        'token==',                         # nor here
        'a==b',
    ])
    def test_ordinary_text_is_untouched(self, text):
        assert redact_text(text) == text

    def test_a_pair_inside_a_value_keeps_its_key(self):
        assert redact_text('sent body=password=hunter2') == 'sent body=password={}'.format(MASK)

    def test_a_form_body_is_redacted_as_a_body(self):
        from ipandora.core.report.redact import redact_body
        assert 'hunter2' not in redact_body('username=alice&password=hunter2')

    def test_through_the_report(self):
        from ipandora.core.report.builder import _redact_exchange
        from ipandora.core.report.render import to_curl
        _ex = _redact_exchange({'method': 'POST', 'url': 'https://x/login?otp_token=777777',
                                'request_body': 'username=alice&password=hunter2',
                                'request_headers': {'Content-Type': 'application/x-www-form-urlencoded'}})
        _text = repr(_ex) + to_curl(_ex)
        assert 'hunter2' not in _text and '777777' not in _text


class TestWhatLeavesForAnAgent:
    """explain_failure / run_tests output goes to an agent, and usually on to a model provider."""

    def test_summary_and_explain_are_masked(self, monkeypatch):
        from ipandora.core.runner import api, store
        from ipandora.core.runner.result import CaseResult, RunResult
        _message = ('AssertionError: login failed\n  [FAIL] token is valid | '
                    "data.token = '{}' body=password=hunter2".format(JWT))
        _run = RunResult(run_id='run-x', cases=[CaseResult(
            nodeid='t.py::test_login', outcome='failed', message=_message, detail=_message)])
        _summary = repr(_run.summary())
        assert JWT not in _summary and 'hunter2' not in _summary
        monkeypatch.setattr(store, 'load', lambda run_id: _run)
        _explained = repr(api.explain('run-x'))
        assert JWT not in _explained and 'hunter2' not in _explained


class TestJudgedValues:
    """A judgement on a credential-named value: its claim and its text (decision 33 §A3)."""

    @pytest.mark.parametrize('text, masked', [
        ("password == 'hunter2'", "password == '{m}'"),
        ("password = 'hunter2' (expected 'hunter2')", "password = '{m}' (expected '{m}')"),  # pragma: allowlist secret
        ("token = 'a' (应为 'b')", "token = '{m}' (应为 '{m}')"),
        ('user.token != abc123', 'user.token != {m}'),
        ('items[0].api_key >= 5', 'items[0].api_key >= {m}'),
        ('session_id < 9', 'session_id < {m}'),
        ('secret > "x"', 'secret > "{m}"'),
        ("[FAIL] password == 'q' (derived) | password = 'w' (expected 'q')",
         "[FAIL] password == '{m}' (derived) | password = '{m}' (expected '{m}')"),
        ("x=1 password = 'p' and name == 'n'", "x=1 password = '{m}' and name == 'n'"),
    ])
    def test_the_value_is_masked(self, text, masked):
        assert redact_text(text) == masked.format(m=MASK)

    @pytest.mark.parametrize('text', [
        'count == 3', "status = 'ok' (expected 'PAID')", "password == ''", "password == '{}'".format(MASK),
        "the password is 'hunter2'",    # no operator
    ])
    def test_the_rest_is_left(self, text):
        assert redact_text(text) == text

    def test_without_spaces_it_is_a_pair(self):
        assert redact_text('password==hunter2') == 'password={}'.format(MASK)

    def test_only_the_judged_value_and_its_expected_one(self):
        # what follows the expected value is not part of it
        assert redact_text("token = 'a' (expected 'b'), status = 'ok'") == \
            "token = '{m}' (expected '{m}'), status = 'ok'".format(m=MASK)
        assert redact_text("token = {m} (expected 'b')".format(m=MASK)) == \
            "token = {m} (expected '{m}')".format(m=MASK)

    def test_a_judgement_on_another_value_first(self):
        # a clause on a value that is no credential does not end the search
        assert redact_text("count == 3 and password == 'p'") == "count == 3 and password == '{}'".format(MASK)

    @pytest.mark.parametrize('text', ['password == ', 'password == ""', "token = '' (expected '')"])
    def test_nothing_to_mask(self, text):
        assert redact_text(text) == text


class TestAKeyAfterAQuote:
    """`"token: abc"` -- a quoted text that is itself `key: value` (CR76)."""

    @pytest.mark.parametrize('text, masked', [
        ('- paragraph: "token: abc"', '- paragraph: "token: {m}"'),        # a page's text in its snapshot
        ('msg="password: hunter"', 'msg="password: {m}"'),                 # a log line quoting it
        ("note 'api_key: z' here", "note 'api_key: {m}' here"),
        ('"token": "x"', '"token": "{m}"'),                                 # a JSON key, as before
    ])
    def test_the_value_is_masked(self, text, masked):
        assert redact_text(text) == masked.format(m=MASK)

    def test_a_key_inside_a_word_is_still_no_key(self):
        assert redact_text('my_token: abc') == 'my_token: {}'.format(MASK)
        assert redact_text('"x"token: abc') == '"x"token: {}'.format(MASK)
        assert redact_text('note "count: 3"') == 'note "count: 3"'
