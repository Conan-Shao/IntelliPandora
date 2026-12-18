# -*- coding: utf-8 -*-
"""
core/assertion/check.py, read exactly: what a Check prints, how a value is cut
for a failure message, the shorthands. Written against the mutants that
survived the assertion suite (docs/design/decisions/33 §A5).
"""
from ipandora.core.assertion import check
from ipandora.core.assertion.check import Check, Kind, Source, brief, failed, gap, passed


class TestHowACheckReads:

    def test_pass_fail_and_gap_with_and_without_evidence(self):
        assert str(Check('状态码为 200', True, 'status = 200', Source.API)) == '[PASS] 状态码为 200 (api) | status = 200'
        assert str(Check('金额', False, 'fee = 3', 'ledger')) == '[FAIL] 金额 (ledger) | fee = 3'
        assert str(Check('金额', False)) == '[FAIL] 金额 (derived)'
        assert str(gap('落库', '没查数据库')) == '[GAP] 落库 (derived) | 没查数据库'
        # a gap is GAP whatever its ok says
        assert str(Check('x', False, kind=Kind.GAP)) == '[GAP] x (derived)'

    def test_the_subject_is_the_claim_or_the_name(self):
        assert Check('友好的名字', True, claim='data.fee <= 100').subject == 'data.fee <= 100'
        assert Check('data.fee <= 100', True).subject == 'data.fee <= 100'
        assert bool(Check('x', False)) is False and bool(Check('x', True)) is True


class TestTheShorthands:

    def test_passed_and_failed(self):
        assert passed('n', 'e', Source.API) == Check(name='n', ok=True, expr='e', src=Source.API)
        assert failed('n', 'e', Source.API) == Check(name='n', ok=False, expr='e', src=Source.API)
        assert passed('n') == Check(name='n', ok=True, expr='', src=Source.DERIVED, kind=Kind.ASSERT)
        assert failed('n') == Check(name='n', ok=False, expr='', src=Source.DERIVED, kind=Kind.ASSERT)

    def test_a_gap(self):
        assert gap('n', 'e', Source.API) == Check(name='n', ok=True, expr='e', src=Source.API, kind=Kind.GAP)
        assert gap('n') == Check(name='n', ok=True, expr='', src=Source.DERIVED, kind=Kind.GAP)
        assert gap('n').is_gap and not passed('n').is_gap


class TestBrief:

    def test_a_value_exactly_at_the_limit_is_whole(self):
        _value = 'a' * 8                                  # repr is 10 characters
        assert brief(_value, limit=10) == repr(_value)
        assert brief(_value, limit=9) != repr(_value)
        assert check.MAX_VALUE_CHARS == 240 and brief('x' * 238) == repr('x' * 238)
        assert brief('x' * 239).endswith('… (truncated; str of 239, 241 chars)')

    def test_masked_before_it_is_cut_and_whole_when_masking_made_it_short(self):
        _value = 'password: ' + 'k' * 60                  # masked, it fits in 40
        assert brief(_value, limit=40) == "'password: ***REDACTED***'"
        assert brief(_value, limit=26) == "'password: ***REDACTED***'"          # 26 characters masked
        assert brief(_value, limit=25).endswith('(truncated; str of 70, 26 chars)')

    def test_a_cut_inside_a_run_drops_the_run(self):
        _out = brief('words ' + 'Z' * 50, limit=20)
        assert _out == "'words … (truncated; str of 56, 58 chars)"

    def test_a_cut_on_a_boundary_keeps_what_it_has(self):
        # the character after the cut is a space: nothing is dropped
        _out = brief('abcdefgh ijklmnop', limit=9)
        assert _out == "'abcdefgh… (truncated; str of 17, 19 chars)"

    def test_the_shape_of_each_kind_of_value(self):
        assert brief(list(range(100)), limit=10).endswith('(truncated; list of 100, 390 chars)')
        assert brief(tuple(range(100)), limit=10).endswith('(truncated; tuple of 100, 390 chars)')
        assert brief({_i: _i for _i in range(30)}, limit=10).endswith('(truncated; dict of 30, 220 chars)')
        assert brief(set(range(100)), limit=10).endswith('(truncated; set of 100, 390 chars)')
        assert brief(b'x' * 100, limit=10).endswith('(truncated; bytes of 100, 103 chars)')
        assert brief(10 ** 50, limit=10).endswith('(truncated; int, 51 chars)')

    def test_a_short_value_is_not_masked_here(self):
        # the report masks it whole; only a value that is going to be cut is masked first
        assert brief('password: x', limit=13) == "'password: x'"
        assert brief('password: x', limit=12) == "'password: *… (truncated; str of 11, 26 chars)"
