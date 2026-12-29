# -*- coding: utf-8 -*-
"""
@File  : journal.py
@Time  : 2026-12-29

What a command has done so far, written as it goes, for whoever is left to
read it when the process that did it is gone (docs/design/decisions/37 §A1).
`ipandora run` is watched by a parent process (ipandora/run/watch.py); the
runner writes here which cases it collected, began and finished
(core/runner/progress.py). Nothing heavy is imported: the parent loads it too.
"""
import json
import os
from typing import Any, Dict, List, Optional


_encode = json.JSONEncoder(ensure_ascii=False, default=str).encode
"""json.dumps() with these options makes an encoder each time: a tenth of a millisecond, for every case."""


class Journal:
    """
    One line of JSON for each entry. Of the process that opened it alone: a case that forks has a copy,
    and what the copy does is not the run.
    """

    def __init__(self, path: str):
        self.path, self._pid = path, os.getpid()
        self._file = None
        self.broken = ''
        """Why it stopped being written: a full disk is no reason to stop the run."""

    def write(self, what: str, flush: bool = True, **data: Any) -> None:
        """`flush=False` when another entry follows at once: they go out together."""
        if self.broken or os.getpid() != self._pid:
            return
        try:
            if self._file is None:
                self._file = os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 'a',
                                       encoding='utf-8', errors='backslashreplace')
            data['what'] = what
            self._file.write(_encode(data) + '\n')
            if flush:
                self._file.flush()
        except (OSError, ValueError, TypeError) as exc:
            self.broken = '{}: {}'.format(type(exc).__name__, exc)


_PENDING: Optional[Journal] = None


def offer(journal: Optional[Journal]) -> None:
    """The journal the next run of this process is to write."""
    global _PENDING
    _PENDING = journal


def take() -> Optional[Journal]:
    """It, once: a case that calls run() itself runs something else."""
    global _PENDING
    _journal, _PENDING = _PENDING, None
    return _journal


def read(path: str) -> List[Dict[str, Any]]:
    """The entries of a journal. The last line may be half of one: the process went while it wrote."""
    _out = []
    try:
        with open(path, encoding='utf-8') as _f:
            for _line in _f:
                try:
                    _entry = json.loads(_line)
                except ValueError:
                    continue
                if isinstance(_entry, dict):
                    _out.append(_entry)
    except OSError:
        pass
    return _out


__all__ = ['Journal', 'offer', 'take', 'read']
