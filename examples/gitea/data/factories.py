"""Data no other case -- in this process, a parallel worker or an earlier run -- will use."""
import itertools
import os

_counter = itertools.count(1)


def unique(prefix: str) -> str:
    return '{}-{}-{}'.format(prefix, os.getpid(), next(_counter))
