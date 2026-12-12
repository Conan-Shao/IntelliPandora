# -*- coding: utf-8 -*-
"""
@File  : test_ids.py
@Time  : 2026-12-12

Run ids are unique, and sort as the runs started (CR59). The id was the
start time to the millisecond and nothing else: 2000 ids made in a row came
out as 5, and two runs starting in the same millisecond -- the workers of a
test suite, an MCP server beside a command line -- shared an archive and an
artifacts folder.
"""
import re
import threading
import time

import pytest

from ipandora.core.eval.run import new_run_id as new_eval_id
from ipandora.core.runner.api import new_run_id
from ipandora.utils.ids import new_id


@pytest.mark.parametrize('make, prefix', [(new_run_id, 'run'), (new_eval_id, 'eval'), (lambda: new_id('merge'), 'merge')])
def test_ids_made_in_the_same_millisecond_differ(make, prefix):
    _ids = [make() for _ in range(2000)]
    assert len(set(_ids)) == len(_ids)
    assert all(re.fullmatch(prefix + r'-\d{8}-\d{6}-\d{3}-[0-9a-f]{12}', _i) for _i in _ids)


def test_many_batches_in_the_same_millisecond_still_differ():
    # 24 random bits gave two alike in about one batch of 2000 in a hundred
    for _ in range(100):
        _ids = [new_id('run') for _ in range(2000)]
        assert len(set(_ids)) == len(_ids)


def test_ids_from_several_threads_at_once_differ():
    _start, _ids = threading.Barrier(8), []

    def _make():
        _start.wait()
        _ids.extend(new_run_id() for _ in range(200))
    _threads = [threading.Thread(target=_make) for _ in range(8)]
    for _t in _threads:
        _t.start()
    for _t in _threads:
        _t.join()
    assert len(set(_ids)) == 1600


def test_sorting_the_names_sorts_the_runs_by_start():
    # the run store lists and prunes by name, newest first
    _earlier = new_run_id()
    time.sleep(0.002)
    _later = new_run_id()
    assert sorted([_later, _earlier]) == [_earlier, _later]
