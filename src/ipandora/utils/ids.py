# -*- coding: utf-8 -*-
"""
@File  : ids.py
@Time  : 2026-12-12

Ids for runs, evaluations and merged reports.

The time first, to the millisecond, so that sorting the names sorts the runs
by when they started (the run store lists and prunes by name); then a few
random characters. The time alone was the whole id, and it is not unique: two
runs starting within the same millisecond -- two processes on one machine, an
MCP server and a command line, the workers of a test suite -- got the same
id, wrote one archive over the other and shared one artifacts folder, which
pytest-playwright empties when a session starts (CR59).
"""
import secrets
from datetime import datetime


def new_id(prefix: str) -> str:
    """
    `<prefix>-YYYYmmdd-HHMMSS-mmm-xxxxxxxxxxxx`: the start time, then 48 random
    bits. 24 were too few: of 2000 ids made in a row, a few hundred share a
    millisecond, and about one such batch in a hundred had two alike.
    """
    return '{}-{}-{}'.format(prefix, datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3], secrets.token_hex(6))


__all__ = ['new_id']
