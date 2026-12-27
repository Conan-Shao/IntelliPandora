# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_known_credentials.py
@Time  : 2026-12-27

A credential a login obtained is in no report, whatever the service calls the field it answers with:
Gitea's is `sha1`, and every report had an administrator's token in clear (decision 36 §A2).
"""
import json
import os
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ipandora.core.report import build_from_run, to_json
from ipandora.core.report.junit import to_junit
from ipandora.core.report.redact import MASK, forget_known
from ipandora.core.report.render import to_html
from ipandora.core.runner import run

SESSION = 'f00dfacef00dfacef00dfacef00dfacef00dface'


@pytest.fixture(autouse=True)
def nothing_known():
    forget_known()
    yield
    forget_known()


@pytest.fixture
def service(monkeypatch, tmp_path):
    """Hands out a token under a name that says nothing, with one it does not mention to anyone."""
    _made = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, body):
            _data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(_data)))
            self.end_headers()
            self.wfile.write(_data)

        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            _made.append('{:040x}'.format(0xabc123456789 + len(_made)))
            self._reply({'id': 7, 'sha1': _made[-1], 'other': SESSION, 'name': 'tests', 'at': '2026-12-27T00:00:00Z'})

        def do_GET(self):
            self._reply({'echo': self.headers.get('Authorization', '').split()[-1], 'user': 'alice'})

    _server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    monkeypatch.setenv('SRV', 'http://127.0.0.1:{}'.format(_server.server_address[1]))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))
    yield _made
    _server.shutdown()
    _server.server_close()


SUITE = '''
    import os
    import pytest
    from ipandora.core import api, auth
    from ipandora.core.assertion import assert_all, field, that

    class Api:
        @api.http.post(os.environ['SRV'] + '/tokens')
        def token(self):
            return {'json': {'name': 'tests'}}
        @api.http.get(os.environ['SRV'] + '/me')
        def me(self):
            return {}

    class Login(auth.Provider):
        def login(self, name, session):
            return auth.Bearer(Api().token().json()['sha1'])
    auth.provider(Login())

    def test_reads():
        with auth.identity('alice'):
            assert_all(field(Api().me(), 'user') == 'alice')

    def test_quotes_it():
        with auth.identity('bob'):
            token = Api().me().json()['echo']
        print('the token is', token)
        assert_all(that('got ' + token, 'token') == 'x')

    def test_raises_with_it():
        with auth.identity('carol'):
            raise OSError('refused: ' + Api().me().json()['echo'])
'''


@pytest.mark.parametrize('workers', [None, 2])
def test_it_is_in_nothing_a_run_leaves(service, tmp_path, workers, capfd):
    if workers:
        pytest.importorskip('xdist')
    _file = tmp_path / 'test_tokens.py'
    _file.write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _run = run(str(_file), baseline='', persist=False, workers=workers)
    assert [_c.outcome for _c in _run.cases] == ['passed', 'failed', 'failed']
    _report = build_from_run(_run)
    _all = {'result': json.dumps(_run.to_dict(), default=str), 'json': to_json(_report), 'html': to_html(_report),
            'junit': to_junit(_report), 'summary': json.dumps(_run.summary()), 'terminal': ''.join(capfd.readouterr())}
    assert len(service) == 3
    for _name, _text in _all.items():
        for _secret in service + [SESSION]:
            assert _secret not in _text, '{} has it'.format(_name)
    # what is not one is still there to read
    _login = next(_e for _e in _run.cases[0].exchanges if _e['role'] == 'login')
    _body = json.loads(_login['response_body'])
    assert _body == {'id': 7, 'sha1': MASK, 'other': MASK, 'name': 'tests', 'at': '2026-12-27T00:00:00Z'}
    assert _run.cases[2].message == 'OSError: refused: ' + MASK
