# -*- coding: utf-8 -*-
"""
core/assertion/collector.py, read exactly: what assert_all and require
accept, record, raise and say. Written against the mutants that survived the
assertion suite (docs/design/decisions/33 §A5).
"""
import sys

import pytest

from ipandora.core import evidence
from ipandora.core.assertion import Check, assert_all, failed, gap, passed, require
from ipandora.core.assertion.collector import _flatten
from ipandora.utils.error import PreconditionNotMet

A, B, C = passed('a'), failed('b', 'b = 1 (expected 2)'), gap('落库', '没查数据库')


class TestWhatIsAccepted:

    def test_nested_lists_tuples_sets_and_none(self):
        assert _flatten([A, None, [B, (C, None)], {passed('d')}]) == [A, B, C, passed('d')]
        assert _flatten([]) == []

    def test_anything_else(self):
        with pytest.raises(TypeError) as exc:
            _flatten([A, True])
        assert str(exc.value) == ("assert_all/require accept Check objects, got 'bool'. "
                                  'A check function must return a Check, not a bool.')


class TestAssertAll:

    def test_holding_returns_every_check_gaps_included(self):
        assert assert_all(A, [C], None) == [A, C]
        assert assert_all() == []

    def test_a_gap_never_fails(self):
        assert assert_all(Check('x', False, kind='gap')) == [Check('x', False, kind='gap')]

    def test_the_message(self):
        with pytest.raises(AssertionError) as exc:
            assert_all(A, B, C, failed('e'))
        assert str(exc.value) == '\n'.join([
            'Assertion failed (2/3 checks failed)',
            '',
            '  [FAIL] b (derived) | b = 1 (expected 2)',
            '  [FAIL] e (derived)',
            '',
            '  passed: a',
            '  not covered: 落库',
        ])

    def test_the_message_with_nothing_passed_and_no_gap(self):
        with pytest.raises(AssertionError) as exc:
            assert_all(B)
        assert str(exc.value) == 'Assertion failed (1/1 checks failed)\n\n  [FAIL] b (derived) | b = 1 (expected 2)'

    def test_every_check_is_recorded_passed_or_not(self, monkeypatch):
        _got = []
        monkeypatch.setattr(evidence, 'add_checks', lambda checks: _got.append(list(checks)))
        assert_all(A, C)
        with pytest.raises(AssertionError):
            assert_all(B)
        assert _got == [[A, C], [B]]

    def test_a_recorder_that_breaks_does_not_fail_the_case(self, monkeypatch):
        def _broken(checks):
            raise RuntimeError('recorder broken')
        monkeypatch.setattr(evidence, 'add_checks', _broken)
        assert assert_all(A) == [A]


class TestRequire:

    def test_met(self, monkeypatch):
        _got = []
        monkeypatch.setattr(evidence, 'add_checks', lambda checks: _got.append(list(checks)))
        assert require(A, C) == [A, C]
        assert _got == [[A, C]]

    def test_unmet_skips_with_the_message(self, monkeypatch):
        _got = []
        monkeypatch.setattr(evidence, 'add_checks', lambda checks: _got.append(list(checks)))
        with pytest.raises(pytest.skip.Exception) as exc:
            require(A, B)
        assert exc.value.msg == ('Precondition not met (1/2 checks failed)\n\n'
                                 '  [FAIL] b (derived) | b = 1 (expected 2)\n\n  passed: a')
        assert _got == [[A, B]]

    def test_unmet_without_pytest(self, monkeypatch):
        monkeypatch.setitem(sys.modules, 'pytest', None)
        with pytest.raises(PreconditionNotMet) as exc:
            require(B)
        assert str(exc.value) == 'Precondition not met (1/1 checks failed)\n\n  [FAIL] b (derived) | b = 1 (expected 2)'

    def test_a_gap_is_not_unmet(self):
        assert require(Check('x', False, kind='gap')) == [Check('x', False, kind='gap')]

    def test_several_passed_and_several_gaps_are_listed_with_commas(self):
        with pytest.raises(AssertionError) as exc:
            assert_all(passed('a'), passed('c'), B, gap('g1'), gap('g2'))
        assert str(exc.value).endswith('  passed: a, c\n  not covered: g1, g2')
