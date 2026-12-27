# -*- coding: utf-8 -*-
"""
@File  : test_response_mutants.py
@Time  : 2026-12-27

core/protocol/http/model/handler/responsehandler.py, read exactly: what a
filter, a loop and a fetch leave behind for the next one, and the corners the
other tests do not reach. Written with the transport mutation suite
(docs/design/decisions/35 §A3).
"""
import logging
from collections import namedtuple

import pytest

from ipandora.core.protocol.http.model.handler import responsehandler as rh
from ipandora.core.protocol.http.model.handler.responsehandler import JsonObject, ResponseHandler, Tag
from test.testresponse.test_response_parsing import handler

ORDERS = [{'id': 1, 's': 'ok', 't': 'a'}, {'id': 2, 's': 'ok', 't': 'b'}, {'id': 3, 's': 'no', 't': 'b'}]


def ids(items):
    return [_x.id for _x in items]


class TestOneAfterAnother:
    """Each of these gave a wrong answer without an error, or never ended (35 §A3)."""

    def test_a_filter_after_one_that_left_nothing(self):
        """`or`: nothing left read as "not filtered yet", and the second filter started from every item."""
        assert handler({'data': ORDERS}).filter(s='closed').filter(t='b').fetch_all() == []
        assert len(handler({'data': ORDERS}).filter(s='closed').filter(t='b')) == 0

    def test_filters_narrow(self):
        assert ids(handler({'data': ORDERS}).filter(s='ok').filter(t='b').fetch_all()) == [2]

    def test_two_filters_of_one_response_are_one(self):
        """filter() narrows the response itself; the guide says to take the first with fetch_all() (CR88)."""
        _r = handler({'data': ORDERS})
        _ok, _no = _r.filter(s='ok'), _r.filter(s='no')
        assert _ok is _no is _r and len(_no) == 0
        _r = handler({'data': ORDERS})
        assert ids(_r.filter(s='ok').fetch_all()) == [1, 2] and ids(_r.filter(s='no').fetch_all()) == [3]

    def test_a_loop_left_early_does_not_move_the_next_one(self):
        """The handler was its own iterator: any() stopped at 1, and the next loop began at 2."""
        _r = handler({'data': ORDERS})
        assert any(_x.s == 'ok' for _x in _r)
        assert any(_x.id == 1 for _x in _r) and ids(_r) == [1, 2, 3]

    def test_a_loop_inside_a_loop(self):
        """It never ended: the inner loop reset the position of the outer one."""
        _r = handler({'data': ORDERS[:2]})
        _pairs = []
        for _a in _r:
            for _b in _r:
                _pairs.append((_a.id, _b.id))
                assert len(_pairs) <= 4
        assert _pairs == [(1, 1), (1, 2), (2, 1), (2, 2)]

    def test_a_loop_keeps_the_filter_and_a_fetch_takes_it(self):
        _r = handler({'data': ORDERS}).filter(t='b')
        assert ids(_r) == [2, 3] and ids(_r) == [2, 3]
        assert _r.fetch_one().id == 2 and ids(_r) == [1, 2, 3]

    def test_fetch_by_index_is_of_what_the_filter_left(self):
        """It took the item from the whole response, where fetch_one() did not."""
        assert handler({'data': ORDERS}).filter(t='b').fetch(0).id == 2
        assert handler({'data': ORDERS}).filter(t='b').fetch(1).id == 3
        assert handler({'data': ORDERS}).filter(s='closed').fetch(0) is None

    @pytest.mark.parametrize('index, id', [(0, 1), (2, 3), (3, 3), (99, 3), (-1, 3), (-3, 1), (-4, 1)])
    def test_fetch_past_an_end_is_the_item_at_that_end(self, index, id):
        assert handler({'data': ORDERS}).fetch(index).id == id

    def test_fetch_last(self):
        assert handler({'data': ORDERS}).fetch_last().id == 3 and handler({'data': []}).fetch_last() is None

    def test_fetch_starts_at_the_first(self):
        assert handler({'data': ORDERS}).fetch().id == 1

    def test_next(self):
        _r = handler({'data': ORDERS[:2]})
        assert (next(_r).id, next(_r).id) == (1, 2)
        with pytest.raises(StopIteration, match='^stop iter test$'):
            next(_r)
        assert next(_r).id == 1

    def test_a_change_to_an_item_does_not_reach_the_response(self):
        _r = handler({'data': ORDERS})
        _r.fetch_one()['id'] = 99
        assert _r.fetch_one().id == 1


class TestFilter:

    def test_what_a_predicate_must_be(self):
        with pytest.raises(TypeError, match=r'^filter\(\) predicate must be callable, got dict$'):
            handler({'data': ORDERS}).filter({'id': 1})

    def test_the_operator_dict_that_was_removed(self):
        with pytest.raises(TypeError) as _e:
            handler({'data': ORDERS}).filter(id={'$gt': 1})
        assert str(_e.value) == ("filter(id={'$gt': 1}): operator dicts were removed, write it in Python -- "
                                 "filter(lambda x: x['id'] ...)")

    def test_a_dict_of_other_keys_is_a_value(self):
        assert ids(handler([{'id': 1, 'm': {'a': 1}}, {'id': 2, 'm': {}}]).filter(m={'a': 1})) == [1]

    def test_every_field_must_be_there_and_equal(self):
        _r = [{'id': 1, 'a': 1, 'b': 2}, {'id': 2, 'a': 1}, {'id': 3, 'a': 1, 'b': 3}]
        assert ids(handler(_r).filter(a=1, b=2)) == [1]

    def test_an_item_without_fields_does_not_end_the_filter(self, caplog):
        with caplog.at_level(logging.DEBUG, logger=rh.__name__):
            assert handler([5, {'id': 1}]).filter(id=1).fetch_all() == [{'id': 1}]
        assert caplog.messages == ['filter skipped non-object item: 5']

    def test_a_predicate_that_says_no_does_not_end_the_filter(self):
        assert handler([1, 5, 2, 7]).filter(lambda x: x > 4).fetch_all() == [5, 7]


class TestParsing:

    def test_a_missing_field_names_those_there(self):
        _o = JsonObject({_k: 1 for _k in 'jihgfedcba'})
        with pytest.raises(AttributeError) as _e:
            _o.nope
        assert str(_e.value) == "response object has no field 'nope' (present: a, b, c, d, e, f, g, h)"
        with pytest.raises(AttributeError, match=r'\(present: <empty>\)$'):
            JsonObject().nope

    def test_a_field_can_be_set(self):
        _o = JsonObject()
        _o.a = 1
        assert _o == {'a': 1} and _o._asdict() == {'a': 1} and type(_o._asdict()) is dict

    def test_bytes_that_are_not_text(self, caplog):
        with caplog.at_level(logging.DEBUG, logger=rh.__name__):
            assert rh.json_to_obj(b'\xff\xfe\x00') == b'\xff\xfe\x00'
        assert caplog.messages[0].startswith("response body is not utf-8, returning raw bytes: 'utf-8' codec can't decode")

    @pytest.mark.parametrize('text, yes', [('{"a": 1}', True), ('1', True), ('<html>', False), ('', False), (None, False)])
    def test_is_json(self, text, yes):
        assert rh.is_json(text) is yes

    def test_items(self):
        _P = namedtuple('P', 'a b')
        assert rh.as_item_list((1, 2)) == [1, 2]
        assert rh.as_item_list(_P(1, 2)) == [_P(1, 2)]
        _l = [1]
        assert rh.as_item_list(_l) is not _l                 # the caller may change it

    def test_contain_dict(self):
        assert rh.contain_dict({'a': 1}, {'a': 1, 'b': 2}) and rh.contain_dict({'a': 1}, {'a': 1})
        assert not rh.contain_dict({'a': 2}, {'a': 1})

    def test_an_index(self):
        for _i, _n in (('0', 1), (0, '1')):
            with pytest.raises(TypeError, match=r'^index {}, length {} must be int\.$'.format(_i, _n)):
                rh.nice_index(_i, _n)
        with pytest.raises(ValueError, match='^length 0 must be > 0$'):
            rh.nice_index()
        assert rh.nice_index(length=1) == 0 and rh.nice_index(1, 2) == 1

    def test_an_item_by_index(self):
        assert rh.get_item_by_index([1, 2]) == 1 and rh.get_item_by_index([1, 2], 1) == 2
        assert rh.get_item_by_index([1], 1) is None and rh.get_item_by_index() is None
        assert rh.get_item_by_index({'a': 1}) == {'a': 1}


class TestTheHandler:

    def test_the_data_is_unwrapped(self):
        assert handler({'data': 1, 'result': 2}).data == 1
        assert handler({'result': 2}).data == 2 and handler({'other': 3}).data == {'other': 3}

    def test_the_code(self, caplog):
        assert handler({'code': 0}).code == 0
        assert handler({'a': 1}).code == '999999'
        with caplog.at_level(logging.INFO, logger=rh.__name__):
            assert handler([1]).code == '999999'
        assert caplog.messages == ['can not parse response code by [1]']

    def test_the_code_of_a_plain_dict(self):
        _r = ResponseHandler()
        _r.origin = {'code': '7'}
        assert _r.code == '7'

    def test_inject(self):
        class _Raw:
            content = b'{"a": 1}'
        _raw = _Raw()
        _r = ResponseHandler()
        assert _r.response is None and _r.origin is None
        assert _r.inject(_raw) is _r and _r.origin == {'a': 1} and _r.response is _raw
        assert ResponseHandler().inject(_raw, content='{"b": 2}').origin == {'b': 2}

    def test_leaving_the_block_closes_the_response(self):
        _seen = []

        class _Raw:
            content = b'{}'

            def __exit__(self, *args):
                _seen.append(args)
        _r = ResponseHandler().inject(_Raw())
        _boom = ValueError('x')
        with pytest.raises(ValueError):
            with _r as _in:
                assert _in is _r
                raise _boom
        assert _seen[0][0] is ValueError and _seen[0][1] is _boom and _seen[0][2] is not None
        with handler({'a': 1}):                              # a response that has nothing to close
            pass

    def test_tags(self):
        assert Tag().is_default and Tag().tag == 'default' and not Tag().is_dp
        assert Tag('t2').is_t2 and not Tag('t2').is_yjb and not Tag('t2').is_default
        _t = Tag()
        assert _t.dp() is _t and _t.is_dp and _t.tag == 'parallel'
        assert _t.t2() is _t and _t.is_t2 and _t.tag == 't2'
        assert _t.yjb() is _t and _t.is_yjb and _t.tag == 'yjb'
        assert ResponseHandler().tag.is_dp and ResponseHandler(Tag('t2')).tag.is_t2
