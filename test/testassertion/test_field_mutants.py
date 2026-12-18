# -*- coding: utf-8 -*-
"""
core/assertion/field.py, read exactly: every judgement's verdict, evidence,
claim, name and dimension. Written against the mutants that survived the
assertion suite (docs/design/decisions/33 §A5).
"""
import operator
from decimal import Decimal

import pytest

import importlib
from ipandora.core.assertion.check import Check, Source
from ipandora.core.assertion.field import Each, Field, that
from ipandora.core.assertion.jsonpath import MISSING

field_module = importlib.import_module('ipandora.core.assertion.field')


def gone(label='data.x', reason='data.x: not found'):
    """A Field whose value is missing, with why."""
    return Field(label, MISSING, reason)


class TestThat:

    def test_its_defaults(self):
        assert (that(3) == 3) == Check(name='value == 3', ok=True, expr='value = 3 (expected 3)',
                                       src=Source.DERIVED, claim='value == 3')

    def test_label_name_and_source(self):
        assert (that(3, 'n', name='三个', src='ledger') == 4) == Check(
            name='三个', ok=False, expr='n = 3 (expected 4)', src='ledger', claim='n == 4')

    def test_repr(self):
        assert repr(that('ab ' * 40, 'v')) == "Field(v='{}… (truncated; str of 120, 122 chars))".format('ab ' * 19 + 'ab')
        assert repr(that([1, 2], 'v').each()) == 'Each(v[*], 2 items)'


class TestEquality:

    def test_equal_and_not_equal(self):
        assert (that(1, 'a') != 2) == Check('a != 2', True, 'a = 1 (expected != 2)', Source.DERIVED,
                                            claim='a != 2')
        assert (that(1, 'a') != 1) == Check('a != 1', False, 'a = 1 (expected != 1)', Source.DERIVED,
                                            claim='a != 1')

    def test_against_another_field(self):
        assert (that(1, 'a') == that(1, 'b')) == Check('a == b', True, 'a = 1 (expected b = 1)', Source.DERIVED,
                                                       claim='a == b')
        assert (that(1, 'a') != that(2, 'b')) == Check('a != b', True, 'a = 1 (expected != b = 2)',
                                                       Source.DERIVED, claim='a != b')

    def test_against_a_missing_field(self):
        _other = gone('b', 'b: not found')
        assert (that(1, 'a') == _other) == Check('a == b', False, 'cannot compare a: b: not found',
                                                 Source.DERIVED, claim='a == b')
        assert (that(1, 'a') != _other) == Check('a != b', False, 'cannot compare a: b: not found',
                                                 Source.DERIVED, claim='a != b')

    def test_a_missing_value_says_why(self):
        assert (gone() == 1) == Check('data.x == 1', False, 'data.x: not found', Source.API, claim='data.x == 1')
        assert (gone() != 1) == Check('data.x != 1', False, 'data.x: not found', Source.API, claim='data.x != 1')

    def test_a_long_expected_value_is_cut_in_the_claim(self):
        _check = that('a', 'v') == 'yz ' * 40
        assert _check.claim == "v == '{}… (truncated; str of 120, 122 chars)".format('yz ' * 19 + 'yz')


class TestOrder:

    @pytest.mark.parametrize('op, symbol, value, ok', [
        (operator.lt, '<', 1, True), (operator.lt, '<', 2, False),
        (operator.le, '<=', 2, True), (operator.le, '<=', 3, False),
        (operator.gt, '>', 3, True), (operator.gt, '>', 2, False),
        (operator.ge, '>=', 2, True), (operator.ge, '>=', 1, False),
    ])
    def test_each_operator(self, op, symbol, value, ok):
        assert op(that(value, 'n'), 2) == Check('n {} 2'.format(symbol), ok,
                                                'n = {} (expected {} 2)'.format(value, symbol),
                                                Source.DERIVED, claim='n {} 2'.format(symbol))

    def test_strings_order_as_strings(self):
        assert (that('b', 's') > 'a').ok and not (that('a', 's') > 'b').ok

    def test_mismatched_types_say_so(self):
        assert (that('3', 'n') > 2) == Check('n > 2', False, "n = '3': expected a number, got str",
                                             Source.DERIVED, claim='n > 2')
        assert (that(3, 's') > 'a') == Check("s > 'a'", False, 's = 3: expected a string, got int',
                                             Source.DERIVED, claim="s > 'a'")
        assert (that(3, 'n') > [1]) == Check('n > [1]', False, 'n = 3: cannot order by a list',
                                             Source.DERIVED, claim='n > [1]')
        assert (that(True, 'b') > 0).expr == 'b = True: expected a number, got bool'

    def test_against_another_field_and_a_missing_one(self):
        assert (that(3, 'a') > that(2, 'b')) == Check('a > b', True, 'a = 3 (expected > b = 2)', Source.DERIVED,
                                                      claim='a > b')
        assert (that(3, 'a') > gone('b', 'b: gone')).expr == 'cannot compare a: b: gone'

    def test_decimal_and_float(self):
        assert (that(Decimal('0.1'), 'd') == 0.1).ok
        assert (that(Decimal('0.3'), 'd') > 0.2).ok


class TestNamedChecks:

    def test_is_in(self):
        assert that('ok', 's').is_in(['ok', 'pending']) == Check(
            "s in ['ok', 'pending']", True, "s = 'ok' (expected in ['ok', 'pending'])", Source.DERIVED,
            claim="s in ['ok', 'pending']")
        assert not that('x', 's').is_in(('ok',)).ok and not that(1, 's').is_in([True]).ok

    def test_not_in(self):
        assert that('x', 's').not_in(['ok']) == Check(
            "s not in ['ok']", True, "s = 'x' (expected not in ['ok'])", Source.DERIVED, claim="s not in ['ok']")
        assert not that('ok', 's').not_in(iter(['a', 'ok'])).ok

    def test_contains(self):
        assert that('hello', 's').contains('ell') == Check(
            "s contains 'ell'", True, "s = 'hello' (expected contains 'ell')", Source.DERIVED,
            claim="s contains 'ell'")
        assert not that('hello', 's').contains('x').ok
        assert that([1, 2], 'l').contains(2).ok and not that([1, 2], 'l').contains(3).ok
        assert that((1, 2), 'l').contains(1).ok and not that([1], 'l').contains(True).ok
        assert that({'k': 1}, 'd').contains('k').ok and not that({'k': 1}, 'd').contains('v').ok
        assert that('hello', 's').contains(1).expr == "s = 'hello': a string can only contain a string"
        assert that(3, 'n').contains(1).expr == 'n = 3: int has no members'

    def test_startswith(self):
        assert that('abc', 's').startswith('ab') == Check(
            "s starts with 'ab'", True, "s = 'abc' (expected starts with 'ab')", Source.DERIVED,
            claim="s starts with 'ab'")
        assert not that('abc', 's').startswith('b').ok
        assert that(3, 's').startswith('a').expr == 's = 3: expected a string, got int'

    def test_matches(self):
        assert that('abc', 's').matches('^a') == Check(
            "s matches '^a'", True, "s = 'abc' (expected matches '^a')", Source.DERIVED, claim="s matches '^a'")
        assert not that('abc', 's').matches('^b').ok
        assert that('xabc', 's').matches('b').ok                           # search, not match
        assert that(3, 's').matches('a').expr == 's = 3: expected a string, got int'
        assert that('a', 's').matches('(').expr.startswith("s = 'a': missing ), unterminated subpattern")

    def test_on_a_missing_value(self):
        for _check in (gone().is_in([1]), gone().not_in([1]), gone().contains(1), gone().startswith('a'),
                       gone().matches('a')):
            assert not _check.ok and _check.expr == 'data.x: not found' and _check.src == Source.API

    def test_a_golden_image_of_a_missing_value(self):
        assert gone().matches_golden('checkout') == Check(
            "data.x matches golden 'checkout'", False, 'data.x: not found', Source.VISUAL,
            claim="data.x matches golden 'checkout'")
        assert Field('shot', MISSING, 'no page', name='结算页').matches_golden('c').name == '结算页'

    def test_a_golden_image_is_handed_on(self, monkeypatch):
        from ipandora.core.assertion import visual
        _seen = {}

        def _fake(value, name, **kwargs):
            _seen.update(kwargs, value=value, name=name)
            return Check('x', True)
        monkeypatch.setattr(visual, 'matches_golden', _fake)
        assert that(b'png', 'shot', name='页').matches_golden('c', tolerance=0.5, mask=['m'], threshold=0.2,
                                                              noise='none') == Check('x', True)
        assert _seen == dict(value=b'png', name='c', label='shot', tolerance=0.5, mask=['m'], threshold=0.2,
                             noise='none', check_name='页')
        that(b'png', 'shot').matches_golden('c')
        assert (_seen['tolerance'], _seen['mask'], _seen['threshold'], _seen['noise'], _seen['check_name']) == \
            (0.0, (), 0.1, 'edges', None)


class TestTransforms:

    def test_len(self):
        assert (that([1, 2], 'l').len() == 2) == Check('len(l) == 2', True, 'len(l) = 2 (expected 2)',
                                                       Source.DERIVED, claim='len(l) == 2')
        assert (that(3, 'n').len() == 1).expr == "n = 3: TypeError: object of type 'int' has no len()"

    def test_decimal(self):
        assert (that('100.50', 'm').decimal() == Decimal('100.5')).ok
        assert (that(' 1 ', 'm').decimal() == 1).ok
        assert (that(0.1, 'm').decimal() == Decimal('0.1')).ok
        assert (that('1_000', 'm').decimal() == 1000).expr == "m = '1_000': ValueError: not a number: '1_000'"
        assert (that('x', 'm').decimal() == 1).expr == "m = 'x': ValueError: not a number: 'x'"
        assert (that('NaN', 'm').decimal() == 1).expr == "m = 'NaN': ValueError: not a finite number: 'NaN'"
        assert (that(True, 'm').decimal() == 1).expr == 'm = True: TypeError: expected a number, got bool'
        assert (that([1], 'm').decimal() == 1).expr == \
            'm = [1]: TypeError: expected a number or numeric string, got list'

    def test_map(self):
        assert (that([1, 2], 'l').map(sum) == 3) == Check('sum(l) == 3', True, 'sum(l) = 3 (expected 3)',
                                                          Source.DERIVED, claim='sum(l) == 3')
        assert (that([1, 2], 'l').map(lambda x: x[0]) == 1).claim == 'f(l) == 1'
        assert (that([1, 2], 'l').map(len, 'count') == 2).claim == 'count == 2'
        assert (that({}, 'd').map(lambda x: x['k']) == 1).expr == "d = {}: KeyError: 'k'"

    def test_a_transform_of_a_missing_value_stays_missing(self):
        assert (gone().len() == 1).expr == 'data.x: not found'
        assert (gone().map(len) == 1).expr == 'data.x: not found'

    def test_a_derived_field_keeps_name_and_source(self):
        _f = Field('a', [1], name='名字', src='ledger').len()
        assert (_f == 1) == Check('名字', True, 'len(a) = 1 (expected 1)', 'ledger', claim='len(a) == 1')

    def test_a_field_is_not_a_judgement(self):
        with pytest.raises(TypeError, match='a field is not a judgement by itself'):
            bool(that(1))
        with pytest.raises(TypeError):
            hash(that(1))


class TestEach:

    def test_all_hold(self):
        assert (that([{'p': 1}, {'p': 2}], 'items').each('p') > 0) == Check(
            'items[*].p > 0', True, 'all 2 items > 0', Source.DERIVED, claim='items[*].p > 0')

    def test_failures_are_named_three_then_counted(self):
        _check = that([0, 0, 0, 0, 0, 1], 'xs').each() > 0
        assert _check == Check('xs[*] > 0', False, '5 of 6 items failed: xs[0] = 0 (expected > 0); '
                                                   'xs[1] = 0 (expected > 0); xs[2] = 0 (expected > 0) (+2 more)',
                               Source.DERIVED, claim='xs[*] > 0')
        _check = that([1, 0, 0, 0], 'xs').each() > 0
        assert _check.expr == ('3 of 4 items failed: xs[1] = 0 (expected > 0); xs[2] = 0 (expected > 0); '
                               'xs[3] = 0 (expected > 0)')
        assert field_module._EACH_SHOWN == 3

    def test_an_element_missing_the_path(self):
        _check = that([{'p': 1}, {}], 'items').each('p') > 0
        assert _check.expr.startswith('1 of 2 items failed: items[1].p: ') and not _check.ok

    def test_empty(self):
        assert (that([], 'xs').each() > 0) == Check(
            'xs[*] > 0', False, 'no items -- nothing was checked (allow_empty=True if an empty list is valid)',
            Source.DERIVED, claim='xs[*] > 0')
        assert (that([], 'xs').each(allow_empty=True) > 0) == Check('xs[*] > 0', True, 'no items', Source.DERIVED,
                                                                    claim='xs[*] > 0')
        # an empty list stays allowed through a transform
        assert (that([], 'xs').each(allow_empty=True).len() > 0).ok

    def test_not_a_list_and_missing(self):
        assert (that(3, 'xs').each() > 0) == Check('xs[*] > 0', False, 'xs = 3 is not a list', Source.DERIVED,
                                                   claim='xs[*] > 0')
        assert (gone('xs', 'xs: gone').each('p') > 0) == Check('xs[*].p > 0', False, 'xs: gone', Source.API,
                                                               claim='xs[*].p > 0')
        assert (that((1, 2), 'xs').each() > 0).ok

    def test_transforms_carry_the_index(self):
        _check = that([[1], [1, 2]], 'xs').each().len() == 1
        assert _check == Check('len(xs[*]) == 1', False, '1 of 2 items failed: len(xs[1]) = 2 (expected 1)',
                               Source.DERIVED, claim='len(xs[*]) == 1')
        _check = that([1, 'a'], 'xs').each().decimal() > 0
        assert _check.expr == "1 of 2 items failed: xs[1] = 'a': ValueError: not a number: 'a'"

    def test_a_transform_of_a_failed_each_keeps_why(self):
        _each = that(3, 'xs', name='名字', src='ledger').each(allow_empty=True)
        assert (_each.len() > 0) == Check('名字', False, 'xs = 3 is not a list', 'ledger', claim='len(xs[*]) > 0')

    def test_name_and_source(self):
        _check = that([1], 'xs', name='全部为正', src='ledger').each() > 0
        assert _check == Check('全部为正', True, 'all 1 items > 0', 'ledger', claim='xs[*] > 0')
        _check = that([0], 'xs', name='全部为正', src='ledger').each() > 0
        assert _check == Check('全部为正', False, '1 of 1 items failed: xs[0] = 0 (expected > 0)', 'ledger',
                               claim='xs[*] > 0')

    def test_named_checks_on_each(self):
        assert (that(['a', 'b'], 't').each().matches('^[a-z]$')).ok
        assert (that(['a', 'B'], 't').each().is_in(['a'])).expr == \
            "1 of 2 items failed: t[1] = 'B' (expected in ['a'])"
        assert (that([1, 2], 't').each() == that(1, 'one')).expr == \
            '1 of 2 items failed: t[1] = 2 (expected one = 1)'
        assert (that([1, 2], 't').each() == gone('one', 'one: gone')).expr == \
            '2 of 2 items failed: cannot compare t[0]: one: gone; cannot compare t[1]: one: gone'

    def test_each_of_each(self):
        with pytest.raises(TypeError, match='each\\(\\) of each\\(\\)'):
            that([[1]], 'xs').each().each()

    def test_an_each_is_a_field(self):
        assert isinstance(that([1], 'x').each(), (Each, Field))


def _brief_at_60(text_len):
    """A list whose repr is `text_len` characters: [ 'aaa…' ]."""
    return ['a' * (text_len - 4)]


class TestTheSecondRun:
    """What the first round of tests still let through."""

    def test_a_decimal_stays_a_decimal(self):
        assert (that(Decimal('2.5'), 'm').decimal() == Decimal('2.5')).ok
        assert (that(Decimal('Infinity'), 'm').decimal() == 1).expr == \
            "m = Decimal('Infinity'): ValueError: not a finite number: Decimal('Infinity')"

    def test_a_transform_of_a_missing_value_keeps_its_label(self):
        assert (gone().len() == 1).claim == 'len(data.x) == 1'
        assert (that({}, 'd').map(lambda x: x['k'], 'k of d') == 1).claim == 'k of d == 1'

    def test_what_bool_says(self):
        with pytest.raises(TypeError) as exc:
            bool(that(1))
        assert str(exc.value) == ('a field is not a judgement by itself: compare it -- '
                                  'field(r, path) > 0 -- or use json_has() to check it exists')

    def test_the_options_in_a_claim_are_cut_at_60(self):
        _fits, _cut = _brief_at_60(60), _brief_at_60(61)
        assert repr(_fits) == brief_repr(_fits) and len(repr(_cut)) == 61
        assert that('x', 's').is_in(_fits).claim == 's in {!r}'.format(_fits)
        assert 'truncated' in that('x', 's').is_in(_cut).claim
        assert 'truncated' in that('x', 's').not_in(_cut).claim
        assert that('x', 's').not_in(_fits).claim == 's not in {!r}'.format(_fits)
        _s60, _s61 = 'b' * 58, 'b' * 59                         # repr: 60 and 61 characters
        for _method in ('contains', 'startswith', 'matches'):
            assert 'truncated' not in getattr(that('x', 's'), _method)(_s60).claim
            assert 'truncated' in getattr(that('x', 's'), _method)(_s61).claim

    def test_a_function_without_a_name(self):
        import functools
        _fn = functools.partial(lambda x, y: x + y, 1)
        assert (that(1, 'n').map(_fn) == 2).claim == 'f(n) == 2'

    def test_an_each_of_a_missing_or_wrong_value(self):
        _each = gone('xs', 'xs: gone').each()
        assert repr(_each) == 'Each(xs[*], 0 items)'
        assert repr(that(3, 'xs').each()) == 'Each(xs[*], 0 items)'
        assert repr(that(3, 'xs').each().len()) == 'Each(len(xs[*]), 0 items)'
        assert (Field('xs', MISSING, 'xs: gone', name='全部').each() > 0).name == '全部'
        assert (that(3, 'xs').each().matches_golden('g')).expr == 'xs = 3 is not a list'
        assert (gone('xs', 'xs: gone').each().matches_golden('g')).expr == 'xs: gone'

    def test_an_each_built_by_hand(self):
        assert (Each('xs', [Field('xs[0]', 1)]) > 0).ok
        assert not (Each('xs', []) > 0).ok                       # empty is not allowed by default

    def test_an_empty_each_keeps_its_source(self):
        assert (that([], 'xs', src='ledger').each() > 0).src == 'ledger'
        assert (that([], 'xs', src='ledger').each(allow_empty=True) > 0).src == 'ledger'

    def test_a_transform_of_an_each_keeps_its_name(self):
        assert (that([[1]], 'xs', name='长度').each().len() == 1).name == '长度'

    def test_any_exception_of_a_map_over_each(self):
        _check = that([{}], 'xs').each().map(lambda x: x['k']) == 1
        assert _check.expr == "1 of 1 items failed: xs[0] = {}: KeyError: 'k'"

    def test_only_the_first_label_is_the_element(self):
        _check = that([1], 'xs').each().map(lambda x: x, 'xs[*] and xs[*]') == 2
        assert _check.expr == '1 of 1 items failed: xs[0] and xs[*] = 1 (expected 2)'

    def test_each_of_each_says(self):
        with pytest.raises(TypeError) as exc:
            that([[1]], 'xs').each().each()
        assert str(exc.value) == 'each() of each() is not supported; use .map() on the element'


def brief_repr(value):
    from ipandora.core.assertion.check import brief
    return brief(value, 60)
