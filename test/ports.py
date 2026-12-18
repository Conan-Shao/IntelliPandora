# -*- coding: utf-8 -*-
"""A port nothing listens on, for the tests of a refused connection."""
import atexit
import socket


def closed_port() -> int:
    """
    A port on 127.0.0.1 that refuses every connection until this process ends: it stays bound and never listens.

    A port found free and closed again is free only for that moment. With two runs of the suite on one machine,
    another process was given it, or a connection was given it as its own port and reached itself, and a test
    that expected a refusal got an answer (A4 of decision 33). A bound port is given to nobody else.
    """
    _s = socket.socket()
    _s.bind(('127.0.0.1', 0))
    atexit.register(_s.close)
    return _s.getsockname()[1]
