# -*- coding: utf-8 -*-
"""
core/assertion/jsonpath.py, read exactly: what a path means and what a
failure to walk it says. Written against the mutants that survived the
assertion suite (docs/design/decisions/33 §A5).
"""
import pytest

from ipandora.core.assertion.jsonpath import MISSING, resolve

BODY = {'data': {'items': [{'name': 'a'}, {'name': 'b'}], '0': 'zero', '': 'empty', 'x.y': 1}}


class TestWhatAPathMeans:

    @pytest.mark.parametrize('path, value', [
        ('', BODY),
        ('data.items[0].name', 'a'),
        ('data.items[-1].name', 'b'),
        ('data.items[ 1 ].name', 'b'),
        ('data.items.1.name', 'b'),
        ('data.items.-2.name', 'a'),
        ('data.0', 'zero'),                       # a numeric key of an object
        ("data['x.y']", 1),
        ('data["x.y"]', 1),
        ("data[ 'x.y' ]", 1),
        ("data['']", 'empty'),                    # A5: the empty key was dropped, and this read `data`
        ('data[""]', 'empty'),
    ])
    def test_reads(self, path, value):
        assert resolve(BODY, path) == (value, '')

    def test_none_is_a_value(self):
        assert resolve({'a': None}, 'a') == (None, '')

    def test_a_tuple_is_a_list(self):
        assert resolve({'a': (5, 6)}, 'a[1]') == (6, '')
        assert resolve({'a': (5, 6)}, 'a.1') == (6, '')


class TestWhereTheWalkStopped:

    @pytest.mark.parametrize('path, reason', [
        ('data.nope', "at 'data': no key 'nope' (present: , 0, items, x.y)"),
        ('nope', "at '<root>': no key 'nope' (present: data)"),
        ('data.items[2]', "at 'data.items': index 2 out of range (len=2)"),
        ('data.items[-3]', "at 'data.items': index -3 out of range (len=2)"),
        ('data.items.name', "at 'data.items': expected an object, found list (use an index like [0] to enter a list)"),
        ('data.items[0].name.x', "at 'data.items.[0].name': expected an object, found str"),
        ('data[0]', "at 'data': expected a list, found dict"),
        ("data['']", None),
    ])
    def test_says_where(self, path, reason):
        _body = {'data': {'items': [{'name': 'a'}, {'name': 'b'}], '0': 1, '': 2, 'x.y': 3}}
        if reason is None:
            assert resolve(_body, path) == (2, '')
            return
        assert resolve(_body, path) == (MISSING, reason)

    def test_the_empty_key_missing(self):
        assert resolve({'a': {'b': 1}}, "a['']") == (MISSING, "at 'a': no key '' (present: b)")
        assert resolve({'a': 5}, "a['']") == (MISSING, "at 'a': expected an object, found int")

    def test_the_keys_listed(self):
        assert resolve({}, 'a') == (MISSING, "at '<root>': no key 'a' (present: <empty>)")
        _eight = {'k{}'.format(_i): _i for _i in range(8)}
        assert resolve(_eight, 'a')[1] == "at '<root>': no key 'a' (present: k0, k1, k2, k3, k4, k5, k6, k7)"
        _nine = {'k{}'.format(_i): _i for _i in range(9)}
        assert resolve(_nine, 'a')[1] == \
            "at '<root>': no key 'a' (present: k0, k1, k2, k3, k4, k5, k6, k7, … (9 keys))"
        _long = {_c * 30: 1 for _c in 'abcdef'}                  # 6 keys, 190 characters listed
        _listed = ', '.join(_c * 30 for _c in 'abcdef')
        assert resolve(_long, 'z')[1] == "at '<root>': no key 'z' (present: {}…)".format(_listed[:160])
        _fits = {_c * 30: 1 for _c in 'abcde'}                    # 158 characters: whole
        assert resolve(_fits, 'z')[1] == "at '<root>': no key 'z' (present: {})".format(
            ', '.join(_c * 30 for _c in 'abcde'))
        assert resolve({1: 'a', 'b': 2}, 'z')[1] == "at '<root>': no key 'z' (present: 1, b)"


class TestABadPath:

    @pytest.mark.parametrize('path, reason', [
        ('data..items', "bad path: empty segment at position 5 in 'data..items'"),
        ('data.', "bad path: empty segment at position 5 in 'data.'"),
        ('data.[0]', "bad path: empty segment at position 5 in 'data.[0]'"),
        ('items[0', "bad path: cannot read 'items[0' at position 5"),
        ('a[x]', "bad path: cannot read 'a[x]' at position 1"),
        ('a[0]b', "bad path: unexpected 'b' at position 4 in 'a[0]b'"),
        ('.a', "bad path: cannot read '.a' at position 0"),
        ("a['x'", "bad path: cannot read \"a['x'\" at position 1"),
    ])
    def test_is_refused_not_reread(self, path, reason):
        assert resolve({'data': {'items': [1]}, 'items': [1], 'a': {'x': 1}}, path) == (MISSING, reason)

    def test_a_path_that_ends_in_a_bracket(self):
        assert resolve({'a': [1, 2]}, 'a[1]') == (2, '')
        assert resolve({'a': {'b': [1]}}, "a['b'][0]") == (1, '')

    def test_any_character_may_start_a_segment(self):
        assert resolve({'a': {'X': 1}}, 'a.X') == (1, '')
        assert resolve({'a': {']': 1}}, 'a.]') == (MISSING, "bad path: cannot read 'a.]' at position 2")

    def test_a_listing_of_exactly_160_characters_is_whole(self):
        _keys = {'a' * 52: 1, 'b' * 52: 2, 'c' * 52: 3}             # 52 * 3 + 2 * 2 = 160
        _listed = ', '.join(sorted(_keys))
        assert len(_listed) == 160
        assert resolve(_keys, 'z')[1] == "at '<root>': no key 'z' (present: {})".format(_listed)
