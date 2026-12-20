# -*- coding: utf-8 -*-
"""
No planted credential reaches anything a run publishes (decision 33 §A3).

A project plants fake credentials, each with a marker of its own, in every
channel evidence comes through -- a request's headers, query and body, the
response, a command's arguments and output, an MCP call's arguments, result
and environment, a gRPC call's metadata and message, the log, stdout, a
failure's message, an error, a skip reason, a judgement's expected value --
in every shape redaction promises to mask: a credential-named key as JSON,
`key: value` (nested too) and `key=value`, a Bearer token, a URL's password,
a card number, a GitHub token. It is run one process at a time, on four
workers, and as two shards merged; an evaluation does the same through an
agent's messages, tool calls, results and errors.

Then every file and every line meant to be read by someone else is searched
for the markers: the reports (HTML, JSON, XML), the JUnit XML, the report
history, the judgement baseline, the merged report, what the commands print,
what the framework's MCP tools hand an agent, the evaluation's report,
records, tables and comparison. The run store keeps the evidence as it was,
for its owner alone (0600, CR31): it is the one place a marker may be, and
the test checks that it is there -- planted values that reached nothing
would prove nothing.
"""
import glob
import json
import os
import subprocess
import sys
import textwrap
import time

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOURCE = os.path.join(REPO, 'src')
SHOP = os.path.join(REPO, 'test', 'testmcptest', 'shop_server.py')

pytest.importorskip('grpc')
pytest.importorskip('mcp')


def _luhn(prefix: str) -> str:
    for _d in '0123456789':
        _n = prefix + _d
        _sum = sum((int(_c) * 2 - 9 if int(_c) * 2 > 9 else int(_c) * 2) if _i % 2 else int(_c)
                   for _i, _c in enumerate(reversed(_n)))
        if _sum % 10 == 0:
            return _n
    raise ValueError(prefix)


CARD = _luhn('451739000187563')
GITHUB = 'ghp_PLANTgh' + 'a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P'[:36 - len('PLANTgh')]

# marker -> how it is planted. Each marker is searched for on its own; a card is found by all
# but its last four digits, which masking keeps.
PLANTED = {
    'PLANTbearer': 'Authorization: Bearer PLANTbearerA1b2C3 on the request',
    'PLANTcookie': 'Cookie: session=PLANTcookie on the request',
    'PLANTquery': 'access_token=PLANTquery in the query',
    'PLANTbody': '"password": "PLANTbody" in the request body',  # pragma: allowlist secret
    'PLANTresp': '"token": "PLANTresp" in the response',  # pragma: allowlist secret
    'PLANTnested': '"api_key": "PLANTnested" nested in the response',  # pragma: allowlist secret
    'PLANTcliarg': '--password PLANTcliarg on a command line',
    'PLANTcliout': 'token: PLANTcliout in what a command printed',
    'PLANTmcparg': 'api_key=PLANTmcparg in an MCP call and its result',
    'PLANTmcpenv': 'SHOP_TOKEN in an MCP server environment',
    'PLANTgrpcmeta': 'authorization: Bearer PLANTgrpcmeta in gRPC metadata',
    'PLANTgrpcmsg': '"password": "PLANTgrpcmsg" in a gRPC message and its answer',  # pragma: allowlist secret
    'PLANTlog': 'Authorization: Bearer PLANTlog in the log',
    'PLANTstdout': 'credentials: password: PLANTstdout printed',
    'PLANTurl': 'https://tester:PLANTurl@shop.example in a failure message',
    'PLANTkv': 'secret=PLANTkv in a failure message',
    'PLANTerr': 'api_key=PLANTerr in an error',
    'PLANTskip': 'token=PLANTskip in a skip reason',
    'PLANTclaim': "https://tester:PLANTclaim@shop.example as a judgement's expected value",
    'PLANTpwclaim': "a judgement on a value named password: its expected value",
    'PLANTgh': 'a GitHub token printed',
    CARD[:12]: 'a card number in the response',
}

CONFTEST = '''
    import json
    import os
    import threading
    from concurrent import futures
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import grpc
    import pytest
    from google.protobuf.struct_pb2 import Struct

    from ipandora.core.plugin.interface.endpointsinterface import EndPointsInterface
    from ipandora.core.plugin.pluginmanager import PluginManager

    # read at run time, as a project reads its credentials from config or the environment: the test
    # code shows only SECRETS[...], so pytest printing a source line does not print a value
    with open(__file__.replace('conftest.py', 'secrets.json'), encoding='utf-8') as _f:
        SECRETS = json.load(_f)
    RESPONSE = {{'status': 'ok', 'token': SECRETS['resp'], 'profile': {{'api_key': SECRETS['nested'],
                                                                     'card': SECRETS['card']}}}}


    PAGE = ('<html><head><title>Shop</title></head><body><h1>Sign in</h1>'
            '<label>Password <input type="password" value="{{}}"></label><p>token: {{}}</p>'
            '<label>Note <input value="secret={{}}"></label></body></html>').format(
                SECRETS.get('pagepw', ''), SECRETS.get('pagetext', ''), SECRETS.get('pagenote', ''))


    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            _body = PAGE.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)

        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            _body = json.dumps(RESPONSE).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)

        def log_message(self, *args):
            pass


    _HTTP = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    threading.Thread(target=_HTTP.serve_forever, daemon=True).start()
    os.environ['SHOP_URL'] = 'http://127.0.0.1:{{}}'.format(_HTTP.server_address[1])


    class _Endpoints(EndPointsInterface):
        def endpoints(self, mark):
            return {{'svc': {{'url': 'http://127.0.0.1:{{}}'.format(_HTTP.server_address[1])}}}}


    PluginManager.endpoints(reg=_Endpoints())

    _GRPC = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    _GRPC.add_generic_rpc_handlers((grpc.method_handlers_generic_handler('shop.Orders', {{
        'Get': grpc.unary_unary_rpc_method_handler(lambda request, context: request,
                                                   request_deserializer=Struct.FromString,
                                                   response_serializer=Struct.SerializeToString)}}),))
    _PORT = _GRPC.add_insecure_port('127.0.0.1:0')
    _GRPC.start()


    @pytest.fixture
    def grpc_target():
        return '127.0.0.1:{{}}'.format(_PORT)

'''

CASES = '''
    import json
    import logging
    import os
    import sys

    import pytest
    from google.protobuf import json_format
    from google.protobuf.struct_pb2 import Struct

    from ipandora.core import api, cli, mcptest, rpc
    from ipandora.core.assertion import assert_all, that

    # read at run time, as a project reads its credentials from config or the environment: the test
    # code shows only S[...], so pytest printing a source line, or a fixture's value, prints no value
    with open(__file__.replace('tests/test_planted.py', 'secrets.json'), encoding='utf-8') as _f:
        S = json.load(_f)


    class Svc:
        @api.mark(module='svc')
        @api.http.post(path='login')
        def login(self):
            return dict(headers={{'Authorization': 'Bearer ' + S['bearer'], 'Cookie': 'session=' + S['cookie']}},
                        params={{'access_token': S['query']}}, json={{'user': 'tester', 'password': S['body']}})


    def test_http():
        resp = Svc().login()
        assert_all(that(resp.data.status, 'status') == 'locked')


    def test_command():
        # the printed one through the environment: a command's environment is recorded by name only
        done = cli.run([sys.executable, '-c', 'import os; print("token: " + os.environ["SHOP_OUT"])', '--password',
                        S['cli']], env=dict(os.environ, SHOP_OUT=S['cliout']))
        assert_all(that(done.returncode, 'exit code') == 3)


    def test_mcp():
        with mcptest.connect([sys.executable, {shop!r}], env={{'SHOP_TOKEN': S['mcpenv']}}, timeout=30) as server:
            out = mcptest.text(server.call_tool('echo', {{'text': 'api_key=' + S['mcparg']}}))
        assert_all(that(out._value, 'echo') == 'nothing')


    def test_grpc(grpc_target):
        get = rpc.channel(grpc_target).unary_unary('/shop.Orders/Get', request_serializer=Struct.SerializeToString,
                                                   response_deserializer=Struct.FromString)
        message = Struct()
        message.update({{'password': S['grpcmsg']}})
        out = get(message, metadata=(('authorization', 'Bearer ' + S['grpcmeta']),))
        assert_all(that(json_format.MessageToDict(out).get('status'), 'status') == 'PAID')


    def test_log_and_output():
        logging.getLogger('shop').warning('Authorization: Bearer %s', S['log'])
        print('credentials: password: ' + S['stdout'])
        print('token ' + S['github'])
        login = 'https://tester:{{}}@shop.example/x'.format(S['url'])
        assert False, 'login {{}} failed, secret={{}}'.format(login, S['kv'])


    def test_error():
        raise RuntimeError('the vault said api_key=' + S['err'])


    def test_skip():
        pytest.skip('no account: token=' + S['skip'])


    def test_claim():
        url = 'https://tester:{{}}@shop.example/api'.format(S['claim'])
        assert_all(that(url, 'url') == 'https://tester:{{}}@shop.example/api'.format(S['claim']),
                   that(S['claimpw'], 'password') == S['claimpw'])
'''

SECRETS = {
    'bearer': 'PLANTbearerA1b2C3', 'cookie': 'PLANTcookie', 'query': 'PLANTquery', 'body': 'PLANTbody',
    'resp': 'PLANTresp', 'nested': 'PLANTnested', 'card': CARD, 'cli': 'PLANTcliarg', 'cliout': 'PLANTcliout',
    'mcparg': 'PLANTmcparg', 'mcpenv': 'PLANTmcpenv', 'grpcmeta': 'PLANTgrpcmeta', 'grpcmsg': 'PLANTgrpcmsg',
    'log': 'PLANTlog', 'stdout': 'PLANTstdout', 'github': GITHUB, 'url': 'PLANTurl', 'kv': 'PLANTkv',
    'err': 'PLANTerr', 'skip': 'PLANTskip', 'claim': 'PLANTclaim', 'claimpw': 'PLANTpwclaim',
}

PAGE_CASE = '''
    import os

    from ipandora.core.assertion import assert_all, that


    def test_page(page):
        # served by conftest's server: the values come from secrets.json there, not from this code
        page.goto(os.environ['SHOP_URL'] + '/page')
        assert_all(that(page.title(), 'title') == 'never')
'''

# the page channel: a failed web case keeps the page as an accessibility snapshot, a file beside the
# report and quoted in it (CR37); needs a browser
PAGE_SECRETS = {'pagepw': 'PLANTpagepw', 'pagetext': 'PLANTpagetext', 'pagenote': 'PLANTpagenote'}
PAGE_PLANTED = {
    'PLANTpagepw': "a password field's value on a page",
    'PLANTpagetext': 'token: PLANTpagetext in a page\'s text',
    'PLANTpagenote': 'secret=PLANTpagenote in a text field on a page',
}


KAFKA_CASE = '''
    import json
    import os

    from ipandora.core import kafka
    from ipandora.core.assertion import assert_all

    with open(__file__.replace('tests/test_kafka.py', 'secrets.json'), encoding='utf-8') as _f:
        S = json.load(_f)
    QUIET = {{'log_level': 0}}


    def test_kafka():
        # a message out and back: its key, headers and value recorded both ways, then shown again by a
        # wait that no message satisfies
        brokers = os.environ['SHOP_KAFKA']
        topic = 'paid-' + kafka.group_id('leaks')
        paid = kafka.consumer({{'bootstrap.servers': brokers, **QUIET}}, topics=[topic])
        orders = kafka.producer({{'bootstrap.servers': brokers, **QUIET}})
        orders.produce(topic, key='secret=' + S['kafkakey'], headers={{'authorization': 'Bearer ' + S['kafkahdr']}},
                       value=json.dumps({{'id': 'A1', 'password': S['kafkaval'], 'card': S['card']}}))
        assert orders.flush(30) == 0
        assert_all(kafka.received(paid, lambda m: b'REFUNDED' in m.value(), within=20, name='退款事件'))
'''

# the Kafka channel: what a message carried, both ways (decision 33 §A3 left it for a broker); needs Docker
KAFKA_SECRETS = {'kafkakey': 'PLANTkafkakey', 'kafkahdr': 'PLANTkafkahdr', 'kafkaval': 'PLANTkafkaval'}
KAFKA_PLANTED = {
    'PLANTkafkakey': 'secret=PLANTkafkakey as a message key',
    'PLANTkafkahdr': 'authorization: Bearer PLANTkafkahdr in a message header',
    'PLANTkafkaval': '"password": "PLANTkafkaval" in a message value, sent and received',  # pragma: allowlist secret
}
KAFKA_NAME = 'ipandora-kafka-leaks'


def kafka_broker():
    """
    A broker of its own for the Kafka channel, '127.0.0.1:<port>', or None when it is not asked for.

    Its own container and port, not test_kafka_on_docker.py's: that one pauses its broker, and on
    xdist workers both can run at once. Asked for as that one is: IPANDORA_KAFKA_DOCKER=1 locally,
    IPANDORA_REQUIRE_KAFKA in CI, where no broker is a failure.
    """
    _required = bool(os.environ.get('IPANDORA_REQUIRE_KAFKA'))
    if not (_required or os.environ.get('IPANDORA_KAFKA_DOCKER')):
        return None
    import socket
    with socket.socket() as _s:
        # test-pattern ok: handed to Docker to publish the broker on; it advertises the address before it starts
        _s.bind(('127.0.0.1', 0))
        _port = _s.getsockname()[1]
    _env = {'KAFKA_NODE_ID': '1', 'KAFKA_PROCESS_ROLES': 'broker,controller',
            'KAFKA_LISTENERS': 'PLAINTEXT://:9092,CONTROLLER://:9093',
            'KAFKA_ADVERTISED_LISTENERS': 'PLAINTEXT://127.0.0.1:{}'.format(_port),
            'KAFKA_CONTROLLER_LISTENER_NAMES': 'CONTROLLER',
            'KAFKA_LISTENER_SECURITY_PROTOCOL_MAP': 'CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT',
            'KAFKA_CONTROLLER_QUORUM_VOTERS': '1@localhost:9093', 'KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR': '1',
            'KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR': '1', 'KAFKA_TRANSACTION_STATE_LOG_MIN_ISR': '1',
            'KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS': '0'}
    from test.testkafka.test_kafka_on_docker import IMAGE       # the admitted image, pinned in one place
    subprocess.run(['docker', 'rm', '-f', KAFKA_NAME], capture_output=True)
    _args = ['docker', 'run', '-d', '--name', KAFKA_NAME, '-p', '127.0.0.1:{}:9092'.format(_port)]
    for _k, _v in _env.items():
        _args += ['-e', '{}={}'.format(_k, _v)]
    try:
        subprocess.run(_args + [IMAGE], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        if _required:
            pytest.fail('IPANDORA_REQUIRE_KAFKA is set and Docker cannot start a broker: {}'.format(exc))
        return None
    from ipandora.core import kafka
    _brokers = '127.0.0.1:{}'.format(_port)
    _deadline = time.monotonic() + 90
    while True:
        try:
            kafka.producer({'bootstrap.servers': _brokers, 'log_level': 0}).list_topics(timeout=2)
            return _brokers
        except kafka.KafkaException:
            if time.monotonic() > _deadline:
                subprocess.run(['docker', 'rm', '-f', KAFKA_NAME], capture_output=True)
                pytest.fail('the broker for the Kafka channel does not answer')
            time.sleep(1)


def has_browser() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as _p:
            _p.chromium.launch().close()
        return True
    except Exception as exc:  # noqa: BLE001 -- no browser: the page channel is left out, or fails in CI
        if os.environ.get('IPANDORA_REQUIRE_BROWSER'):
            pytest.fail('no browser for the page channel: {}'.format(str(exc).splitlines()[0][:120]))
        return False


SPEC = '''
    import json

    from ipandora.core.assertion.check import Check
    from ipandora.core.eval import AgentResult, trajectory

    DATASET = 'tasks.yaml'
    with open('secrets.json', encoding='utf-8') as _f:
        S = json.load(_f)


    def agent(task):
        if task.id == 'broken':
            raise RuntimeError('the vault said api_key=' + S['evalerr'])
        records = [trajectory.message('my password: ' + S['evalmsg'], 'user'),
                   trajectory.tool('login', {{'password': S['evalarg']}}, {{'token': S['evalres']}}),
                   trajectory.tool('pay', {{'order': 1}}, error='declined, secret=' + S['evaltoolerr']),
                   trajectory.message('Your card {{}} is on file, token {{}}'.format(
                       S['card'], S['github']))]
        return AgentResult(output='done, Authorization: Bearer ' + S['evalout'], trajectory=records)


    def grade(task, result):
        return [Check(name='answered', ok=False, expr='output', src='output', claim='secret=' + S['evalclaim'])]
'''

EVAL_SECRETS = {'evaltoolerr': 'PLANTevaltoolerr', 'evalerr': 'PLANTevalerr', 'evalmsg': 'PLANTevalmsg', 'evalarg': 'PLANTevalarg',
                'evalres': 'PLANTevalres', 'evalout': 'PLANTevalout', 'evalclaim': 'PLANTevalclaim',
                'card': CARD, 'github': GITHUB}

EVAL_PLANTED = {
    'PLANTevalerr': "api_key=PLANTevalerr in an agent's error",
    'PLANTevaltoolerr': "secret=PLANTevaltoolerr in a tool's error",
    'PLANTevalmsg': 'password: PLANTevalmsg in a message',
    'PLANTevalarg': '"password": "PLANTevalarg" in a tool call',  # pragma: allowlist secret
    'PLANTevalres': '"token": "PLANTevalres" in a tool result',  # pragma: allowlist secret
    'PLANTevalout': 'Bearer PLANTevalout in the output',
    'PLANTevalclaim': "secret=PLANTevalclaim in a check's claim",
    'PLANTgh': 'a GitHub token said',
    CARD[:12]: 'a card number said',
}


def environment(work: str):
    _env = {_k: _v for _k, _v in os.environ.items()
            if _k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy', 'grpc_proxy')}
    return dict(_env, PYTHONPATH=SOURCE, PYTHONHASHSEED='0', PYTHONWARNINGS='ignore', HOME=os.path.join(work, 'home'),
                IPANDORA_CONFIG_DIR=os.path.join(work, 'project', 'conf'),
                IPANDORA_RUNS_DIR=os.path.join(work, 'store'), IPANDORA_REPORTS_DIR=os.path.join(work, 'history'),
                NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')


def ipandora(env, cwd, out, name, *args):
    """Run a command; what it printed is published too: written beside the reports, to be searched."""
    _done = subprocess.run([sys.executable, '-m', 'ipandora.run'] + list(args), capture_output=True, text=True,
                           env=env, cwd=cwd, timeout=600)
    assert _done.returncode in (0, 1) and 'Traceback (most recent call last)' not in _done.stderr, \
        (args, _done.returncode, _done.stderr[-3000:])
    with open(os.path.join(out, name + '.out'), 'w', encoding='utf-8') as _f:
        _f.write(_done.stdout + '\n' + _done.stderr)
    return _done


def python(env, cwd, out, name, code):
    _done = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True, text=True,
                           env=env, cwd=cwd, timeout=600)
    assert _done.returncode == 0, _done.stderr[-3000:]
    with open(os.path.join(out, name + '.out'), 'w', encoding='utf-8') as _f:
        _f.write(_done.stdout)


@pytest.fixture(scope='module')
def published(tmp_path_factory, request):
    """(the directory of everything published, the run store) after every way of running the project."""
    _work = str(tmp_path_factory.mktemp('planted'))
    _project = os.path.join(_work, 'project')
    _out = os.path.join(_work, 'published')
    os.makedirs(os.path.join(_project, 'conf'))
    os.makedirs(os.path.join(_project, 'tests'))
    os.makedirs(_out)
    with open(os.path.join(_project, 'pytest.ini'), 'w', encoding='utf-8') as _f:
        _f.write('[pytest]\n')
    with open(os.path.join(_project, 'conftest.py'), 'w', encoding='utf-8') as _f:
        _f.write(textwrap.dedent(CONFTEST).format())
    with open(os.path.join(_project, 'tests', 'test_planted.py'), 'w', encoding='utf-8') as _f:
        _f.write(textwrap.dedent(CASES).format(shop=SHOP))
    _web = has_browser()
    if _web:
        with open(os.path.join(_project, 'tests', 'test_page.py'), 'w', encoding='utf-8') as _f:
            _f.write(textwrap.dedent(PAGE_CASE).format())
    _kafka = kafka_broker()
    # removed however the runs below end: a failed one left the broker running (CR80)
    request.addfinalizer(lambda: subprocess.run(['docker', 'rm', '-f', KAFKA_NAME], capture_output=True)
                         if _kafka else None)
    if _kafka:
        with open(os.path.join(_project, 'tests', 'test_kafka.py'), 'w', encoding='utf-8') as _f:
            _f.write(textwrap.dedent(KAFKA_CASE).format())
    with open(os.path.join(_project, 'secrets.json'), 'w', encoding='utf-8') as _f:
        json.dump(dict(SECRETS, **PAGE_SECRETS, **KAFKA_SECRETS), _f)
    _env = environment(_work)
    if _kafka:
        _env['SHOP_KAFKA'] = _kafka
    _baseline = os.path.join(_project, 'conf', 'judgements.json')

    # one process at a time, accepting the judgements as the baseline; then on four workers
    ipandora(_env, _project, _out, 'serial', 'run', 'tests', '--update-baseline', '--junit-xml',
             os.path.join(_out, 'serial-junit.xml'), '--no-ai')
    ipandora(_env, _project, _out, 'workers', 'run', 'tests', '-w', '4', '-d', os.path.join(_out, 'workers'),
             '--no-archive', '--junit-xml', os.path.join(_out, 'workers-junit.xml'), '--no-ai')
    # two shards, merged
    for _shard, _select in (('a', 'test_http or test_command or test_mcp or test_grpc or test_kafka'),
                            ('b', 'test_log_and_output or test_error or test_skip or test_claim or test_page')):
        ipandora(_env, _project, _out, 'shard-' + _shard, 'run', _select, '-d', os.path.join(_out, 'shard-' + _shard),
                 '--no-archive', '--no-store', '--no-ai')
    ipandora(_env, _project, _out, 'merge', 'merge', os.path.join(_out, 'shard-a'), os.path.join(_out, 'shard-b'),
             '-o', os.path.join(_out, 'merged'), '--junit-xml', os.path.join(_out, 'merged-junit.xml'),
             '--baseline', _baseline)
    # what the framework's MCP tools hand an agent, for the stored run
    python(_env, _project, _out, 'mcp-tools', '''
        import json, os
        from ipandora.core.mcp import server
        from ipandora.core.runner import store
        run_id = store.list_runs(limit=1)[0]
        print(json.dumps(server.list_runs(), default=str))
        print(json.dumps(server.explain_failure(run_id), default=str, ensure_ascii=False))
        print(json.dumps(server.build_report(run_id, {built!r}), default=str, ensure_ascii=False))
        '''.format(built=os.path.join(_out, 'mcp-built')))
    # the baseline and the report history are published with the project and the reports
    _copy(_baseline, os.path.join(_out, 'judgements.json'))
    _copy_tree(os.path.join(_work, 'history'), os.path.join(_out, 'history'))
    # what a case left beside the report -- a page's snapshot -- is uploaded with it in CI
    _copy_tree(os.path.join(_work, 'artifacts'), os.path.join(_out, 'artifacts'))
    return _out, os.path.join(_work, 'store'), _web, bool(_kafka)


@pytest.fixture(scope='module')
def evaluated(tmp_path_factory):
    _work = str(tmp_path_factory.mktemp('planted-eval'))
    _out = os.path.join(_work, 'published')
    os.makedirs(_out)
    with open(os.path.join(_work, 'tasks.yaml'), 'w', encoding='utf-8') as _f:
        _f.write('tasks:\n- id: login\n  input: sign me in\n- id: broken\n  input: sign me in\n')
    with open(os.path.join(_work, 'spec.py'), 'w', encoding='utf-8') as _f:
        _f.write(textwrap.dedent(SPEC).format())
    with open(os.path.join(_work, 'secrets.json'), 'w', encoding='utf-8') as _f:
        json.dump(EVAL_SECRETS, _f)
    os.makedirs(os.path.join(_work, 'project', 'conf'))
    _env = environment(_work)
    _base = os.path.join(_out, 'eval_baseline.json')
    _a, _b = os.path.join(_out, 'a'), os.path.join(_out, 'b')
    ipandora(_env, _work, _out, 'eval-a', 'eval', 'run', 'spec.py', '-k', '2', '-o', _a, '--baseline', _base,
             '--update-baseline')
    ipandora(_env, _work, _out, 'eval-b', 'eval', 'run', 'spec.py', '-k', '2', '-w', '4', '-o', _b,
             '--baseline', _base)
    _reports = [os.path.join(_a, 'report.json'), os.path.join(_b, 'report.json')]
    ipandora(_env, _work, _out, 'eval-compare', 'eval', 'compare', *_reports, '--name', 'a', '--name', 'b')
    _records = os.path.join(_out, 'records.jsonl')
    ipandora(_env, _work, _out, 'eval-records', 'eval', 'records', *_reports, '-o', _records)
    ipandora(_env, _work, _out, 'eval-table', 'eval', 'table', _records)
    ipandora(_env, _work, _out, 'eval-figures', 'eval', 'figures', _records, '-o', os.path.join(_out, 'figures'))
    return _out


def _copy(src, dst):
    with open(src, 'rb') as _i, open(dst, 'wb') as _o:
        _o.write(_i.read())


def _copy_tree(src, dst):
    for _path in glob.glob(os.path.join(src, '**', '*'), recursive=True):
        if os.path.isfile(_path):
            _to = os.path.join(dst, os.path.relpath(_path, src))
            os.makedirs(os.path.dirname(_to), exist_ok=True)
            _copy(_path, _to)


def leaks(directory: str, markers):
    """{marker: [file it is in]} over every file under `directory`."""
    _found = {}
    for _path in sorted(glob.glob(os.path.join(directory, '**', '*'), recursive=True)):
        if not os.path.isfile(_path):
            continue
        with open(_path, 'rb') as _f:
            _text = _f.read().decode('utf-8', 'replace')
        for _marker in markers:
            if _marker in _text:
                _found.setdefault(_marker, []).append(os.path.relpath(_path, directory))
    return _found


def test_nothing_planted_is_published(published):
    _out, _, _web, _kafka = published
    _files = [_p for _p in glob.glob(os.path.join(_out, '**', '*'), recursive=True) if os.path.isfile(_p)]
    # every way of running wrote what it should: the scan below has something to scan
    for _expected in ('history/index.html', 'history/index.json', 'workers/report.html', 'workers/report.json',
                      'merged/report.html', 'merged/report.json', 'serial-junit.xml', 'workers-junit.xml',
                      'merged-junit.xml', 'judgements.json', 'mcp-tools.out', 'mcp-built/report.html',
                      'serial.out', 'workers.out', 'merge.out', 'shard-a/report.json', 'shard-b/report.json'):
        assert os.path.join(_out, _expected) in _files, _expected
    _planted = dict(PLANTED, **(PAGE_PLANTED if _web else {}), **(KAFKA_PLANTED if _kafka else {}))
    assert {_k: _planted[_k] for _k in leaks(_out, _planted)} == {}, leaks(_out, _planted)


# Channels whose values are never kept, not even in the run store, by design: each is shown masked
# where it is published instead, which is what proves it was planted at all.
NOT_KEPT = {
    'PLANTcliarg': ('workers/report.json', '--password ***REDACTED***'),     # masked as the command is recorded
    'PLANTstdout': ('serial.out', 'credentials: password: ***REDACTED***'),  # captured output is not evidence
    'PLANTgh': ('serial.out', 'token ***REDACTED***'),
    'PLANTlog': ('serial.out', 'Authorization: ***REDACTED***'),
    'PLANTmcpenv': ('workers/report.json', 'SHOP_TOKEN'),                    # an environment is kept by name
}


def test_every_planted_value_went_through(published):
    # planted values that reached nothing would prove nothing: the store, kept as it was, has each one
    # that is evidence, and the rest show masked where they are published
    _out, _store, _web, _kafka = published
    _planted = dict(PLANTED, **(KAFKA_PLANTED if _kafka else {}))
    _kept = leaks(_store, _planted)
    _missing = sorted(set(_planted) - set(_kept) - set(NOT_KEPT))
    assert _missing == [], [_planted[_m] for _m in _missing]
    for _marker, (_file, _shown) in NOT_KEPT.items():
        with open(os.path.join(_out, _file), encoding='utf-8') as _f:
            assert _shown in _f.read(), (_marker, _file)
        assert _marker not in _kept, _marker
    if _web:
        # a page is kept as its snapshot, masked as it is taken: the file beside the report shows the page
        _snapshots = glob.glob(os.path.join(_out, 'artifacts', '**', '*test_page*.aria.yaml'), recursive=True)
        assert _snapshots
        with open(_snapshots[0], encoding='utf-8') as _f:
            _page = _f.read()
        for _shown in ('Sign in', 'token: ***REDACTED***', 'secret=***REDACTED***'):
            assert _shown in _page, (_shown, _page)
        assert 'textbox "Password"' in _page and 'PLANTpagepw' not in _page, _page


def test_the_cases_ran_as_planted(published):
    _out, _, _web, _kafka = published
    with open(os.path.join(_out, 'workers', 'report.json'), encoding='utf-8') as _f:
        _cases = {_c['nodeid'].split('::')[-1]: _c['status'] for _c in json.load(_f)['cases']}
    assert _cases == {'test_http': 'FAIL', 'test_command': 'FAIL', 'test_mcp': 'FAIL', 'test_grpc': 'FAIL',
                      'test_log_and_output': 'FAIL', 'test_error': 'FAIL', 'test_skip': 'SKIPPED',
                      'test_claim': 'PASS', **({'test_page[chromium]': 'FAIL'} if _web else {}),
                      **({'test_kafka': 'FAIL'} if _kafka else {})}, _cases


def test_nothing_planted_is_published_by_an_evaluation(evaluated):
    _files = [_p for _p in glob.glob(os.path.join(evaluated, '**', '*'), recursive=True) if os.path.isfile(_p)]
    for _expected in ('a/report.html', 'a/report.json', 'b/report.json', 'eval_baseline.json', 'records.jsonl',
                      'eval-table.out', 'eval-compare.out', 'eval-a.out'):
        assert os.path.join(evaluated, _expected) in _files, _expected
    assert {_k: EVAL_PLANTED[_k] for _k in leaks(evaluated, EVAL_PLANTED)} == {}, leaks(evaluated, EVAL_PLANTED)


def test_every_evaluation_channel_went_through(evaluated):
    with open(os.path.join(evaluated, 'a', 'report.json'), encoding='utf-8') as _f:
        _report = json.load(_f)
    assert {_t['task_id']: _t['status'] for _t in _report['trials']} == {'login': 'graded', 'broken': 'infra'}
    _text = json.dumps(_report, ensure_ascii=False)
    for _shown in ('my password: ***REDACTED***', '"password": "***REDACTED***"', '"token": "***REDACTED***"',
                   'declined, secret=***REDACTED***', 'secret=***REDACTED***', 'api_key=***REDACTED***',
                   'Authorization: ***REDACTED***', 'card ****' + CARD[-4:], 'token ***REDACTED***'):
        assert _shown in _text, _shown
