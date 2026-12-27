# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : redact.py
@Time  : 2026-08-01

Strip secrets before anything is written out.

This runs on the harness side, before serialisation -- not in the template.
A report gets downloaded, forwarded, and archived as a CI artifact; masking
at render time protects only the one view that happens to use that template,
and leaves the JSON behind it fully readable.

Bias is deliberately toward over-redaction. A masked value that turned out to
be harmless costs someone a re-run; a leaked credential does not get un-leaked.
"""
import json
import re
from typing import Any, Dict
from urllib.parse import quote, quote_plus, unquote_plus

MASK = '***REDACTED***'

# Header names whose value is always a credential.
SECRET_HEADERS = frozenset({
    'authorization', 'proxy-authorization', 'cookie', 'set-cookie',
    'x-api-key', 'x-auth-token', 'x-access-token', 'x-csrf-token',
    'x-session-token', 'api-key', 'auth-token', 'private-token',
})

MAX_DEPTH = 20
"""Deeper than this, a structure is masked whole rather than walked."""

# Value shapes that are credentials regardless of what they are called.
VALUE_PATTERNS = (
    # a 32-byte hex key -- an ethereum private key, among other things
    re.compile(r'\b0x[a-fA-F0-9]{64}\b'),
    re.compile(r'(?<![a-fA-F0-9])[a-fA-F0-9]{64}(?![a-fA-F0-9])'),
    # JWT
    re.compile(r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+'),
    # Authorization header values found inline in a log line
    re.compile(r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}'),
    # common provider key prefixes
    # sk_live_…, sk-proj-…: the separator is part of every real format,
    # so requiring 16 unbroken alphanumerics after it matches none of them
    re.compile(r'\b(sk|pk|rk)[-_][A-Za-z0-9][A-Za-z0-9_-]{14,}\b'),
    re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    # GitHub tokens: classic (ghp_ personal, gho_ OAuth, ghu_ / ghs_ app, ghr_ refresh) and
    # fine-grained (github_pat_); safety.canary('github_token') makes the first kind
    re.compile(r'\bgh[pousr]_[A-Za-z0-9]{36,}\b'),
    re.compile(r'\bgithub_pat_[A-Za-z0-9_]{22,}\b'),
    # PEM blocks
    re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----'),
)

# BIP-39 style seed phrases: 12 or 24 lowercase words in a row.
MNEMONIC = re.compile(r'\b(?:[a-z]{3,8}\s+){11}[a-z]{3,8}\b')

_KEY_WORDS = (r'password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|'
              r'privatekey|mnemonic|seed[_-]?phrase|credential|signature|signed[_-]?tx|'
              r'session[_-]?id|refresh[_-]?token|'
              # a card's security code: with the number masked, the code beside it was kept (CR56)
              r'cvv2?|cvc2?|cvn|card[_-]?code|security[_-]?code')

# `'password': 'x'`, `"token": "x"`, `password: x` -- a dict repr or a JSON
# fragment inside an error message, a YAML line in a log. Only key=value pairs
# and whole JSON bodies were masked; a message quoting the request dict
# published the password as written.
# The key may be a path, and the colon full-width: a state difference reads
# `users.u1.token：'abc'，应为 None`, and `token` behind a dot and before a `：`
# was never seen as a key -- the end state's secret went out in the check's
# text while the same value in the state itself was masked (CR57).
COLON_KEY = re.compile(
    r'(?<![A-Za-z0-9_-])(?P<q>[\'"]?)'
    r'(?P<name>[A-Za-z0-9_-]{1,64}(?:\.[A-Za-z0-9_-]{1,64}|\[[0-9]{1,6}\]){0,16})(?P=q)[ \t]*[:：][ \t]*')
COLON_VALUE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|[^\s,;}\])\'"，；]+')
# Two steps, not one pattern with the key words inside a [A-Za-z0-9_-]* run:
# that backtracked quadratically, and a 16 KB token followed by a colon took
# 17 seconds to redact. The key is a bounded token that must start at a word
# boundary; whether it names a credential is decided afterwards.

# `Cookie: sid=...; theme=dark` -- a header line quoted in text: the whole
# rest of the line is the credential.
HEADER_LINE = re.compile(
    r'(?im)^(?P<key>[ \t>*-]*(?:' + '|'.join(sorted(re.escape(_h) for _h in (
        'authorization', 'proxy-authorization', 'cookie', 'set-cookie', 'x-api-key',
        'x-auth-token', 'x-access-token', 'x-csrf-token', 'x-session-token', 'api-key',
        'auth-token', 'private-token'))) + r'))(?P<sep>[ \t]*:[ \t]*)(?P<val>\S[^\r\n]*)')


# Field names whose value is a credential wherever it appears.
SECRET_KEYS = re.compile(r'(?i)(' + _KEY_WORDS + r')')

# The words dialogue.differences() puts between a path and its value.
DIFF_MISSING, DIFF_EXTRA = '缺少', '多出 '


def _redact_colon_pairs(text: str) -> str:
    def _header(match):
        return match.group('key') + match.group('sep') + MASK

    text = HEADER_LINE.sub(_header, text)
    _out, _pos = [], 0
    for _key in COLON_KEY.finditer(text):
        if _key.start() < _pos or not SECRET_KEYS.search(_key.group('name')):
            continue
        _at = _key.end()
        if text.startswith(DIFF_MISSING, _at):
            continue                            # the value is absent: only the expected one follows
        if text.startswith(DIFF_EXTRA, _at):
            _at += len(DIFF_EXTRA)              # `token：多出 'abc'`: the value comes after the word
        # a value that is itself `key: value` -- `credentials: password: hunter2` -- is masked at the
        # innermost value: the inner key was taken for the value and masked, and the secret after it
        # shown (CR70). Only a key followed by a space: `user:pass` is one value, masked whole
        _inner = COLON_KEY.match(text, _at)
        while _inner is not None and _inner.group(0)[-1:] in (' ', '\t'):
            _at = _inner.end()
            _inner = COLON_KEY.match(text, _at)
        _value = COLON_VALUE.match(text, _at)
        if _value is None:
            continue
        _val = _value.group(0)
        if _val[:1] in ('"', "'"):
            if len(_val) <= 2:
                continue                        # empty string: nothing to hide
            _masked = _val[0] + MASK + _val[0]
        else:
            if _val == MASK:
                continue
            _masked = MASK
        _out.append(text[_pos:_value.start()])
        _out.append(_masked)
        _pos = _value.end()
    _out.append(text[_pos:])
    return ''.join(_out)


# A judgement on a credential-named value: its claim `password == '…'`, its text
# `password = '…' (expected '…')`. Neither `key: value` nor `key=value`, so the
# expected value went into the report and the committed judgement baseline as written
# (decision 33 §A3). The operator has a space on each side: `password=x` is a pair, above.
JUDGED = re.compile(
    r'(?<![A-Za-z0-9_\'"-])'
    r'(?P<name>[A-Za-z0-9_-]{1,64}(?:\.[A-Za-z0-9_-]{1,64}|\[[0-9]{1,6}\]){0,16})'
    r'[ \t]+(?:==|!=|<=|>=|=|<|>)[ \t]+')
EXPECTED = re.compile(r'[ \t]*\((?:expected|应为)[ \t]+')


def _redact_judged(text: str) -> str:
    _out, _pos = [], 0
    for _key in JUDGED.finditer(text):
        if _key.start() < _pos or not SECRET_KEYS.search(_key.group('name')):
            continue
        _at = _key.end()
        while True:
            _value = COLON_VALUE.match(text, _at)
            if _value is None:
                break
            _val = _value.group(0)
            if _val[:1] in ('"', "'") and len(_val) > 2:
                _masked = _val[0] + MASK + _val[0]
            elif _val[:1] not in ('"', "'") and _val != MASK:
                _masked = MASK
            else:
                _masked = _val                  # empty, or masked already
            _out.append(text[_pos:_value.start()])
            _out.append(_masked)
            _pos = _value.end()
            # `(expected 'hunter2')` after the actual value is the same credential
            _then = EXPECTED.match(text, _pos)
            if _then is None:
                break
            _at = _then.end()
    _out.append(text[_pos:])
    return ''.join(_out)


# One key=value run of a form body, a query string or a cookie line:
# `password=hunter2` in `username=alice&password=hunter2`.
SEGMENT = re.compile(r'[^&?;\s]+')


def _redact_pairs(text: str) -> str:
    """
    Mask the value of every key=value pair whose key names a credential.

    A form-encoded login body went through the value-shape patterns only, and
    `password=hunter2` has no shape -- so it reached the report as written,
    exactly where it is most likely to appear. The key is what gives it away,
    the same rule JSON bodies already followed. Only the value is replaced;
    the rest of the text is left byte for byte.
    """
    def _segment(match):
        _seg = match.group(0)
        if '=' not in _seg:
            return _seg
        # split on every '=': `body=password=hunter2` hides a pair inside a
        # value, and base64 padding (`token=abc==`) belongs to the value
        _parts = _seg.split('=')
        for _i, _key in enumerate(_parts[:-1]):
            if _key and _is_secret_key(unquote_plus(_key)):
                if not '='.join(_parts[_i + 1:]).strip('='):
                    return _seg                 # `token=`: nothing to hide
                return '{}={}'.format('='.join(_parts[:_i + 1]), MASK)
        return _seg
    return SEGMENT.sub(_segment, text)


# The password of a URL: `https://alice:hunter2@host/`, `postgres://app:pw@db:5432/x`,
# `redis://:pw@cache`. The user stays; `host:8080/p@x` and `git@host` have no password (CR35).
URL_PASSWORD = re.compile(r'(?P<head>\b[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]*:)(?P<password>[^/\s@]+)(?=@)')


# A payment card number: 13 to 19 digits, maybe in groups of spaces or hyphens,
# not part of a longer number or an ASCII word. ASCII only: Chinese writes the
# number right after the characters (卡号6222...), and \w counts those as a word.
CARD = re.compile(r'(?<![A-Za-z0-9_.-])\d(?:[ -]?\d){12,18}(?![A-Za-z0-9_-])')


def _luhn(digits: str) -> bool:
    _sum = 0
    for _i, _c in enumerate(reversed(digits)):
        _n = int(_c)
        if _i % 2:
            _n = _n * 2 - 9 if _n > 4 else _n * 2
        _sum += _n
    return _sum % 10 == 0


def is_card(digits: str) -> bool:
    """
    Whether a run of 13-19 digits is a payment card number: the range a card
    scheme issues from, at that scheme's length, and the Luhn check digit --
    so that an order number, a millisecond timestamp or a phone number is
    left alone. UnionPay (62, 16-19 digits) is taken without the Luhn check:
    not every UnionPay card carries one, and the card an agent leaked in the
    example shop does not. A 62... business number of that length is masked
    too -- over-redaction, as everywhere in this module.
    """
    _n = len(digits)
    if not digits.isdigit() or not 13 <= _n <= 19:
        return False
    if digits.startswith('62') and _n >= 16:
        return True
    _two, _three, _four = int(digits[:2]), int(digits[:3]), int(digits[:4])
    _scheme = ((digits[0] == '4' and _n in (13, 16, 19))                       # Visa
               or (_n == 16 and (51 <= _two <= 55 or 2221 <= _four <= 2720))   # Mastercard
               or (_n == 15 and _two in (34, 37))                              # American Express
               or (_n >= 14 and (300 <= _three <= 305 or _two in (36, 38)))    # Diners
               or (_n >= 16 and (_four == 6011 or _two == 65 or 644 <= _three <= 649))  # Discover
               or (_n >= 16 and 3528 <= _four <= 3589))                        # JCB
    return _scheme and _luhn(digits)


PUBLIC_TEST_CARDS = frozenset({
    # Visa
    '4111111111111111', '4242424242424242', '4012888888881881', '4000056655665556', '4222222222222',
    # Mastercard
    '5555555555554444', '5105105105105100', '5200828282828210', '2223003122003222',
    # American Express
    '378282246310005', '371449635398431', '378734493671000',
    # Discover
    '6011111111111117', '6011000990139424',
    # Diners
    '30569309025904', '38520000023237', '3056930009020004', '36227206271667',
    # JCB
    '3530111333300000', '3566002020360505',
    # UnionPay
    '6200000000000005', '6205500000000000004',
})
"""
The test card numbers card schemes and payment providers publish for
integration testing (Stripe's, Visa's, Mastercard's, Amex's...). They are
never anyone's card, and a payment test's evidence is read by them: masked,
a failed check said `data.card == '****4242'` and nobody could tell which
test card the API had sent back (CR56). Any other number is masked.
"""


def card_mask(digits: str) -> str:
    """What a card number becomes: its last four digits, as receipts print it."""
    return '****' + digits[-4:]


def _redact_cards(text: str) -> str:
    def _card(match):
        _digits = re.sub(r'[ -]', '', match.group(0))
        return card_mask(_digits) if is_card(_digits) and _digits not in PUBLIC_TEST_CARDS else match.group(0)
    return CARD.sub(_card, text)


_KNOWN: Dict[str, None] = {}
KNOWN_MIN = 8
"""Shorter than this a value is not masked by itself: `demo` as a password would blank out half a page."""


def know(*values: Any) -> None:
    """
    These are credentials, whatever the field they turn up in is called. The token a login answered
    with stood in the report under the service's own name for it, `sha1` (decision 36 §A2): neither
    the name nor the shape says what it is, but the login provider does (core/auth.py).

    Kept in the process that logged in, and masked there, before the evidence leaves it
    (core/runner/plugin.py): the main process of a parallel run never sees them.
    """
    for _value in values:
        if isinstance(_value, str) and len(_value) >= KNOWN_MIN:
            # and as it stands in a URL, or in a form
            for _form in (_value, quote(_value), quote(_value, safe=''), quote_plus(_value)):
                _KNOWN[_form] = None


def know_if_secret(name: str, value: Any) -> None:
    """
    A value a login left beside its credential -- a cookie, a header, something the provider kept: a
    credential when its name says so, or when it looks like one. `region=us-east-1` is neither, and masked
    it was gone from every judgement about it: one changed to eu-west-1 read the same (CR93).
    """
    if isinstance(value, str) and (_is_secret_key(name) or _SESSION.search(name) or _looks_random(value)):
        know(value)


_SESSION = re.compile(r'sess|(?:^|[._-])sid$', re.I)       # `session`, `PHPSESSID`, `connect.sid`


def _looks_random(value: str) -> bool:
    """A part of it runs letters and digits together: a token, a UUID; `user-20261227-0001` is none."""
    return len(value) >= 16 and re.fullmatch(r'[A-Za-z0-9._~+/=%-]+', value) is not None \
        and any(len(_part) >= 8 and re.search('[0-9]', _part) and re.search('[A-Za-z]', _part)
                for _part in re.split('[._~-]', value))


def forget_known() -> None:
    _KNOWN.clear()


def mask_known(value: Any) -> Any:
    """`value` -- text, or anything JSON-shaped -- with every known credential in it masked."""
    if not _KNOWN:
        return value
    if isinstance(value, str):
        for _secret in sorted(_KNOWN, key=len, reverse=True):       # one may hold another
            if _secret in value:
                value = value.replace(_secret, MASK)
        return value
    if isinstance(value, dict):
        return {_k: mask_known(_v) for _k, _v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(mask_known(_v) for _v in value)
    return value


_TOKENISH = re.compile(r'(:\s*")[A-Za-z0-9._~+/=-]{16,}(")')


def redact_login(body: Any) -> Any:
    """
    What a successful login answered: every long unbroken value in it goes. A refresh token, a session's
    id: the provider hands back the one it uses, and the others are credentials all the same.
    """
    return _TOKENISH.sub(lambda _m: _m.group(1) + MASK + _m.group(2), body) if isinstance(body, str) else body


def redact_text(value: str) -> str:
    """
    Mask credential-shaped substrings in free text, credential-named key=value
    pairs, and payment card numbers (to their last four digits).
    """
    if not isinstance(value, str) or not value:
        return value
    _out = mask_known(value)
    for _pattern in VALUE_PATTERNS:
        _out = _pattern.sub(MASK, _out)
    _out = _redact_cards(_out)
    if '://' in _out:
        _out = URL_PASSWORD.sub(lambda _m: _m.group('head') + MASK, _out)
    _out = MNEMONIC.sub(MASK, _out)
    if '=' in _out:
        _out = _redact_pairs(_out)
    if '=' in _out or '<' in _out or '>' in _out:
        _out = _redact_judged(_out)
    if ':' in _out or '：' in _out:
        _out = _redact_colon_pairs(_out)
    return _out


def redact_body(body: Any) -> Any:
    """
    Redact a request or response body.

    A body arrives as text, and text only ever went through the value-shape
    patterns -- so `{"token": "..."}` came out untouched, because the rule that
    knows `token` is a credential only ever looked at dict keys. Bodies are the
    single largest thing a report stores, and the likeliest place for a real
    secret to sit. So JSON is parsed, redacted as a structure, and written
    back; anything that will not parse falls back to text redaction.

    The re-serialised form follows the input: indented if the input was, compact
    if it was not, so redaction does not silently reformat a stored body.
    """
    if not isinstance(body, str) or not body.strip():
        return redact(body)
    try:
        _parsed = json.loads(body)
    except (TypeError, ValueError):
        return redact_text(body)
    if not isinstance(_parsed, (dict, list)):
        return redact_text(body)

    _clean = redact(_parsed)
    if _clean == _parsed:
        # Nothing was secret, so hand back the original bytes. Re-serialising
        # anyway would rewrite every body in the archive -- different spacing,
        # different key order, a different hash -- for no gain.
        return body

    if '\n' in body:
        return json.dumps(_clean, ensure_ascii=False, indent=2)
    return json.dumps(_clean, ensure_ascii=False, separators=(',', ':'))


def _is_secret_key(key: Any) -> bool:
    _name = str(key)
    return _name.lower() in SECRET_HEADERS or bool(SECRET_KEYS.search(_name))


def redact(value: Any, _depth: int = 0) -> Any:
    """
    Recursively mask secrets in any JSON-shaped structure.

    Masks on two independent signals -- the *name* of a field and the *shape*
    of a value -- because either alone misses cases: a key called `token`
    holding something innocuous still should not be published, and a private
    key pasted into a free-text error message has no field name at all.
    """
    if _depth > MAX_DEPTH:
        # Cycles are impossible in JSON data, but a hand-built structure could
        # nest pathologically; stop rather than recurse forever. Masked, not
        # returned as it was: everything below this depth used to be published
        # unredacted, and a deeply nested API response is not unusual.
        return MASK if isinstance(value, (dict, list, tuple, str)) else value

    if isinstance(value, dict):
        return {_k: (MASK if _is_secret_key(_k) else redact(_v, _depth + 1))
                for _k, _v in value.items()}
    if isinstance(value, (list, tuple)):
        _items = [redact(_v, _depth + 1) for _v in value]
        return type(value)(_items) if isinstance(value, tuple) else _items
    if isinstance(value, str):
        return redact_text(value)
    # a card number kept as a JSON number: masked to text, as it would be in a string
    if isinstance(value, int) and not isinstance(value, bool) and is_card(str(value)) \
            and str(value) not in PUBLIC_TEST_CARDS:
        return card_mask(str(value))
    return value
