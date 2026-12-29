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
import tempfile
from typing import Any, Dict, List, Optional


_encode = json.JSONEncoder(ensure_ascii=False, default=str).encode
"""json.dumps() with these options makes an encoder each time: a tenth of a millisecond, for every case."""


class Journal:
    """
    One line of JSON for each entry, in a file with no name: it holds the evidence of the cases, credentials
    and all, and what is left of it when every process that has it is killed is nothing. A child made by fork
    has it open too. Written by the process that calls `mine()` alone: a case that forks has a copy, and what
    the copy does is not the run.
    """

    def __init__(self):
        _fd, _path = tempfile.mkstemp(prefix='ipandora-run-')
        try:
            os.unlink(_path)
        except OSError:
            os.close(_fd)
            raise
        self._file = os.fdopen(_fd, 'w+', encoding='utf-8', errors='backslashreplace')
        self._pid = os.getpid()
        self.broken = ''
        """Why it stopped being written: a full disk is no reason to stop the run."""

    def mine(self) -> 'Journal':
        """This process writes it from now on."""
        self._pid = os.getpid()
        return self

    def write(self, what: str, flush: bool = True, **data: Any) -> None:
        """`flush=False` when another entry follows at once: they go out together."""
        if self.broken or os.getpid() != self._pid:
            return
        try:
            data['what'] = what
            self._file.write(_encode(data) + '\n')
            if flush:
                self._file.flush()
        except (OSError, ValueError, TypeError) as exc:
            self.broken = '{}: {}'.format(type(exc).__name__, exc)


    def read(self) -> List[Dict[str, Any]]:
        """The entries. The last line may be half of one: the process went while it wrote."""
        _out = []
        try:
            self._file.seek(0)
            for _line in self._file:
                try:
                    _entry = json.loads(_line)
                except ValueError:
                    continue
                if isinstance(_entry, dict):
                    _out.append(_entry)
        except (OSError, ValueError):
            pass
        return _out

    def close(self) -> None:
        self._file.close()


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


__all__ = ['Journal', 'offer', 'take']
