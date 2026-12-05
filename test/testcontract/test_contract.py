# -*- coding: utf-8 -*-
"""
@File  : test_contract.py
@Time  : 2026-12-05

Contract baselines (core/contract.py, docs/design/decisions/27): an MCP
server's whole surface and a command-line tool's options and subcommands,
kept as a baseline and compared, each change classified as breaking,
compatible, a description, or something that cannot be told.

The MCP server is catalog_server.py, built with the official SDK; its
version 2 changes its surface in every way the classification knows.
"""
import json
import os
import sys
import textwrap

import pytest

from ipandora.core import cli, contract
from ipandora.core.assertion.check import Kind
from ipandora.core.evidence import recorder
from ipandora.core.triage.rules import Category, classify

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG = [sys.executable, os.path.join(HERE, 'catalog_server.py')]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from ipandora.core.assertion import visual
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'home' / 'runs'))


@pytest.fixture
def case():
    recorder.begin('test_contract::case')
    yield recorder.current()
    recorder.end('test_contract::case')


def kinds(changes):
    return [(_c['kind'], _c['what'], _c['detail']) for _c in changes]


class TestSchemas:
    """What a change of a JSON Schema means depends on which way the data goes."""

    def test_types(self):
        _s, _n = {'type': 'string'}, {'type': ['string', 'null']}
        assert kinds(contract.schema_changes(_s, _n, 'x', 'input')) == [('compatible', 'x', '类型从 string 变成 null/string')]
        assert contract.schema_changes(_s, _n, 'x', 'output')[0]['kind'] == 'breaking'     # callers may now get null
        assert contract.schema_changes(_n, _s, 'x', 'output')[0]['kind'] == 'compatible'
        assert contract.schema_changes({'type': 'integer'}, {'type': 'string'}, 'x', 'input')[0]['kind'] == 'breaking'

    def test_enums(self):
        _a, _b = {'enum': ['a', 'b']}, {'enum': ['a', 'b', 'c']}
        assert contract.schema_changes(_a, _b, 'x', 'input')[0]['kind'] == 'compatible'
        assert contract.schema_changes(_b, _a, 'x', 'input')[0]['detail'] == '可选值去掉了 "c"'
        assert contract.schema_changes(_b, _a, 'x', 'input')[0]['kind'] == 'breaking'
        assert contract.schema_changes(_a, _b, 'x', 'output')[0]['kind'] == 'breaking'     # a value callers never saw
        assert contract.schema_changes({}, _a, 'x', 'input')[0]['kind'] == 'breaking'      # a limit where there was none

    def test_properties_and_required(self):
        _old = {'type': 'object', 'properties': {'a': {'type': 'string'}, 'b': {'type': 'string'}}, 'required': ['a']}
        _new = {'type': 'object', 'properties': {'a': {'type': 'string'}, 'c': {'type': 'string'}}, 'required': ['a', 'c']}
        assert kinds(contract.schema_changes(_old, _new, 'P', 'input')) == [
            ('breaking', 'P b', '参数没有了'), ('breaking', 'P c', '新增了必填参数')]
        _opt = dict(_new, required=['a'])
        assert ('compatible', 'P c', '新增了可选参数') in kinds(contract.schema_changes(_old, _opt, 'P', 'input'))
        assert ('compatible', 'P c', '结果里新增了字段') in kinds(contract.schema_changes(_old, _opt, 'P', 'output'))
        _loose = dict(_old, required=[])
        assert ('compatible', 'P a', '不再必填') in kinds(contract.schema_changes(_old, _loose, 'P', 'input'))
        assert ('breaking', 'P a', '不再一定会有') in kinds(contract.schema_changes(_old, _loose, 'P', 'output'))

    def test_nested_and_lists(self):
        _old = {'properties': {'address': {'properties': {'city': {'type': 'string'}}},
                               'tags': {'type': 'array', 'items': {'type': 'string'}}}}
        _new = {'properties': {'address': {'properties': {}},
                               'tags': {'type': 'array', 'items': {'type': 'integer'}}}}
        assert kinds(contract.schema_changes(_old, _new, 'R', 'output')) == [
            ('breaking', 'R address.city', '结果里的字段没有了'), ('breaking', 'R tags[]', '类型从 string 变成 integer')]

    def test_what_it_cannot_tell_fails(self):
        _c = contract.schema_changes({'type': 'string', 'pattern': 'a'}, {'type': 'string', 'pattern': 'b'}, 'x', 'input')
        assert _c[0]['kind'] == 'unknown' and 'pattern' in _c[0]['detail']
        assert contract.schema_changes({'minimum': 0}, {'minimum': 1}, 'x', 'input')[0]['kind'] == 'unknown'

    def test_words_are_descriptions(self):
        assert [_c['kind'] for _c in contract.schema_changes({'description': 'a', 'title': 'A'},
                                                             {'description': 'b', 'title': 'B'}, 'x', 'input')] == \
            ['description', 'description']


class TestWhatCR41Found:
    """docs/design/reviews/41-CR41.md: false alarms of the classification, each failing before its fix."""

    def test_an_enum_in_another_order_is_no_change(self):
        assert contract.schema_changes({'enum': ['a', 'b']}, {'enum': ['b', 'a']}, 'x', 'input') == []

    def test_a_nested_model_is_compared_field_by_field(self):
        # pydantic writes a model parameter as $defs plus $ref: a field added inside it read "$defs changed, cannot tell"
        _old = {'type': 'object', 'properties': {'to': {'$ref': '#/$defs/Address'}},
                '$defs': {'Address': {'type': 'object', 'properties': {'city': {'type': 'string'}}, 'required': ['city']}}}
        _new = json.loads(json.dumps(_old))
        _new['$defs']['Address']['properties']['zip'] = {'type': 'string'}
        _items = lambda _s: {'tool ship': {'input': _s}}
        assert kinds(contract.compare(_items(_old), _items(_new))) == [
            ('compatible', 'tool ship 的参数 to.zip', '新增了可选参数')]
        assert kinds(contract.compare(_items(_new), _items(_old))) == [('breaking', 'tool ship 的参数 to.zip', '参数没有了')]

    def test_an_optional_written_as_any_of(self):
        # pydantic writes `str | None` as anyOf of two plain types: a widening, not "anyOf changed, cannot tell"
        _str = {'type': 'string', 'title': 'Note'}
        _optional = {'anyOf': [{'type': 'string'}, {'type': 'null'}], 'default': None, 'title': 'Note'}
        assert kinds(contract.schema_changes(_str, _optional, 'P', 'input')) == [
            ('compatible', 'P', '类型从 string 变成 null/string')]
        assert contract.schema_changes(_str, _optional, 'P', 'output')[0]['kind'] == 'breaking'
        # an anyOf that says more than types is still not reasoned about
        _rich = {'anyOf': [{'type': 'string', 'pattern': '^A'}, {'type': 'null'}]}
        assert contract.schema_changes(_str, _rich, 'P', 'input')[0]['kind'] == 'unknown'

    def test_what_cannot_be_told_fails_the_judgement(self, case, tmp_path):
        contract.save_baseline(str(tmp_path / 'conf' / contract.BASELINE_NAME), {'surfaces': {'mcp shop': {'items': {
            'tool a': {'input': {'properties': {'x': {'type': 'string', 'pattern': '^A'}}}}}}}})
        _now = contract.Surface(kind='mcp', name='shop', items={
            'tool a': {'input': {'properties': {'x': {'type': 'string', 'pattern': '^B'}}}}})
        _c = contract.no_breaking_change(_now)
        assert not _c.ok and '无法判断：工具 a 的参数 x' in _c.expr

    def test_a_prompt_argument_taken_away(self):
        _old = {'prompt p': {'arguments': {'x': {'required': True}, 'y': {'required': False}}}}
        _new = {'prompt p': {'arguments': {'x': {'required': True}}}}
        assert kinds(contract.compare(_old, _new)) == [('breaking', 'prompt p 的参数 y', '参数没有了')]

    def test_subcommands_from_a_group_of_choices_alone(self):
        _help = 'usage: shop [-h] {list,show,delete} ...\n\npositional arguments:\n  {list,show,delete}\n'
        _s = cli.surface(cli.run([sys.executable, '-c', 'import sys; sys.stdout.write(sys.argv[1])', _help]))
        assert sorted(_s.items) == ['command delete', 'command list', 'command show']

    def test_update_takes_only_cases_that_failed_on_their_contract(self, tmp_path):
        # a case that failed on something else -- the product answered wrongly -- does not get to move the baseline
        from types import SimpleNamespace as NS
        _file = tmp_path / 'surface.json'
        _file.write_text(json.dumps({'kind': 'mcp', 'name': 'shop', 'items': {'tool a': {}}}), encoding='utf-8')
        _artifact = {'kind': contract.ARTIFACT, 'path': str(_file), 'group': 'mcp shop'}

        def _case(outcome, *checks):
            return NS(nodeid='t::' + outcome, outcome=outcome, artifacts=[_artifact], checks=list(checks))
        _contract_only = _case('failed', {'ok': False, 'src': 'schema', 'kind': 'assert'})
        _also_wrong = _case('failed', {'ok': False, 'src': 'schema', 'kind': 'assert'},
                            {'ok': False, 'src': 'api', 'kind': 'assert'})
        assert 'mcp shop' in contract.updated_baseline({}, NS(cases=[_contract_only]))['surfaces']
        assert contract.updated_baseline({}, NS(cases=[_also_wrong])) == {'surfaces': {}}
        assert contract.updated_baseline({}, NS(cases=[_case('error')])) == {'surfaces': {}}

    def test_a_model_that_contains_itself(self):
        _tree = {'$defs': {'Node': {'type': 'object', 'properties': {'next': {'$ref': '#/$defs/Node'}}}},
                 'properties': {'root': {'$ref': '#/$defs/Node'}}}
        assert contract.inline_refs(_tree) == {
            'properties': {'root': {'type': 'object', 'properties': {'next': {'$ref': '#/$defs/Node'}}}}}

    def test_every_page_of_every_declared_list(self):
        pytest.importorskip('mcp')
        from types import SimpleNamespace as NS
        from ipandora.core import mcptest

        class _Server:
            asked = []
            client = NS(server_info=NS(name='paged'), server_capabilities=NS(tools=object(), prompts=None,
                                                                            resources=object()))

            def list_tools(self, cursor=None):
                self.asked.append(('tools', cursor))
                _page = {None: (['a', 'b'], 'p2'), 'p2': (['c'], None)}[cursor]
                return NS(tools=[NS(name=_n, description='', inputSchema={}) for _n in _page[0]], next_cursor=_page[1])

            def list_resources(self, cursor=None):
                self.asked.append(('resources', cursor))
                return NS(resources=[], next_cursor=None)

            def list_resource_templates(self, cursor=None):
                self.asked.append(('templates', cursor))
                return NS(resource_templates=[], next_cursor=None)

            def list_prompts(self, cursor=None):
                raise AssertionError('prompts are not declared: never asked')
        _s = mcptest.surface(_Server())
        assert sorted(_s.items) == ['tool a', 'tool b', 'tool c'] and _s.key == 'mcp paged'
        assert _Server.asked == [('tools', None), ('tools', 'p2'), ('resources', None), ('templates', None)]

    def test_a_cursor_that_never_ends_is_said(self, monkeypatch):
        pytest.importorskip('mcp')
        from types import SimpleNamespace as NS
        from ipandora.core import mcptest
        monkeypatch.setattr(mcptest, 'PAGES', 3)
        _server = NS(client=NS(server_info=NS(name='loop'), server_capabilities=NS(tools=object(), prompts=None,
                                                                                    resources=None)),
                     list_tools=lambda cursor=None: NS(tools=[], next_cursor='again'))
        assert mcptest.surface(_server).notes == ['more than 3 pages of tools']

    def test_on_a_real_server(self):
        pytest.importorskip('mcp')
        from ipandora.core import mcptest

        def _read(version):
            with mcptest.connect([sys.executable, os.path.join(HERE, 'model_server.py')], timeout=20,
                                 env={'V': version}) as _server:
                return mcptest.surface(_server)
        assert '$defs' in _read('1').items['tool ship']['input']
        assert kinds(contract.compare(_read('1').items, _read('2').items)) == [
            ('compatible', 'tool ship 的参数 to.zip', '新增了可选参数')]


class TestItems:

    def test_tools_prompts_and_what_is_listed(self):
        _old = {'tool a': {'description': 'A', 'input': {}, 'output': {'type': 'object'}},
                'tool gone': {}, 'prompt p': {'arguments': {'x': {'required': True}, 'y': {'required': False}}},
                'template t://{id}': {'description': '', 'mime': 'text/plain'}}
        _new = {'tool a': {'description': 'A!', 'input': {}},
                'tool new': {}, 'prompt p': {'arguments': {'x': {'required': True}, 'y': {'required': True}}},
                'template t://{id}': {'description': '', 'mime': 'application/json'}}
        _changes = kinds(contract.compare(_old, _new))
        assert _changes == [
            ('breaking', 'tool gone', '没有了'),
            ('breaking', 'prompt p 的参数 y', '变成必填'),
            ('breaking', 'tool a', '不再声明结果的 schema（结构化结果没有了）'),
            ('unknown', 'template t://{id}', 'mime 从 "text/plain" 变成 "application/json"，无法判断是否兼容'),
            ('compatible', 'tool new', '新增'),
            ('description', 'tool a', '描述变了')]

    def test_nothing_changed(self):
        _items = {'tool a': {'input': {'type': 'object'}}}
        assert contract.compare(_items, json.loads(json.dumps(_items))) == []


class TestTheMcpServer:

    @staticmethod
    def read(version):
        pytest.importorskip('mcp')
        from ipandora.core import mcptest
        with mcptest.connect(CATALOG, timeout=20, env={'CATALOG_VERSION': version}) as _server:
            return mcptest.surface(_server)

    def test_its_surface(self, case):
        _s = self.read('1')
        assert _s.key == 'mcp catalog' and _s.notes == []
        assert sorted(_s.items) == ['prompt describe', 'tool retire', 'tool search', 'tool stock']
        assert _s.items['tool search']['input']['properties']['sort']['enum'] == ['price', 'name', 'newest']
        assert 'total' in _s.items['tool search']['output']['properties']
        assert _s.items['prompt describe']['arguments'] == {'sku': {'required': True, 'description': ''}}
        # the listings the surface was read with are in the evidence like any request
        assert {'tools/list', 'prompts/list'} <= {_e['url'] for _e in case.exchanges}

    def test_every_change_of_version_2(self, case):
        _changes = kinds(contract.compare(self.read('1').items, self.read('2').items))
        assert _changes[:6] == [
            ('breaking', 'tool retire', '没有了'),
            ('breaking', 'prompt describe 的参数 tone', '新增了必填参数'),
            ('breaking', 'tool search 的参数 region', '新增了必填参数'),
            ('breaking', 'tool search 的参数 sort', '可选值去掉了 "newest"'),
            ('breaking', 'tool search 的结果 total', '结果里的字段没有了'),
            ('unknown', 'tool stock 的参数 sku',
             'schema 的 pattern 变了（"^SKU-\\\\d+$" → "^[A-Z]+-\\\\d+$"），无法判断是否兼容')]
        assert ('compatible', 'tool price', '新增') in _changes
        assert ('compatible', 'tool search 的参数 page', '新增了可选参数') in _changes
        assert ('description', 'tool search', '描述变了') in _changes


class TestTheJudgement:

    def surface(self, **items):
        return contract.Surface(kind='mcp', name='shop', items=dict(items) or {'tool a': {'input': {}}})

    def test_no_baseline_is_a_gap(self, case):
        _c = contract.no_breaking_change(self.surface())
        assert _c.is_gap and _c.ok and _c.name == 'MCP 服务 shop：没有基准' and '--update-baseline' in _c.expr
        assert [_a['kind'] for _a in case.artifacts] == ['contract-surface']        # kept for --update-baseline

    def test_against_the_baseline(self, case, tmp_path):
        _path = str(tmp_path / 'conf' / contract.BASELINE_NAME)
        _base = {'tool a': {'input': {}}, 'tool b': {'input': {}}}
        contract.save_baseline(_path, {'surfaces': {'mcp shop': {'items': _base}}})
        _same = contract.no_breaking_change(self.surface(**_base))
        assert _same.ok and _same.expr == '2 项，基准 2 项，没有变化'
        assert _same.claim == 'MCP 服务 shop 的能力面没有破坏性变化（基准 {}）'.format(contract.digest(_base))
        _added = contract.no_breaking_change(self.surface(**dict(_base, **{'tool c': {}})))
        assert _added.ok and '兼容：工具 c 新增' in _added.expr
        _taken = contract.no_breaking_change(self.surface(**{'tool a': {'input': {}}}))
        assert not _taken.ok and _taken.src == 'schema' and '破坏性：工具 b 没有了' in _taken.expr

    def test_a_baseline_edited_by_hand_is_a_different_claim(self, case, tmp_path):
        # what --fail-on-weakened sees: the claim names the baseline
        _path = str(tmp_path / 'conf' / contract.BASELINE_NAME)
        contract.save_baseline(_path, {'surfaces': {'mcp shop': {'items': {'tool a': {'input': {}}}}}})
        _before = contract.no_breaking_change(self.surface()).claim
        contract.save_baseline(_path, {'surfaces': {'mcp shop': {'items': {}}}})
        assert contract.no_breaking_change(self.surface()).claim != _before

    def test_updating_judges_against_itself(self, case, monkeypatch):
        from ipandora.core.assertion import visual
        monkeypatch.setenv(visual.UPDATE_VAR, '1')
        _c = contract.no_breaking_change(self.surface())
        assert _c.ok and not _c.is_gap and contract.digest(self.surface().items) in _c.claim

    def test_what_could_not_be_read_is_said(self, case, tmp_path):
        _s = self.surface()
        _s.notes.append('more than 100 pages of tools')
        contract.save_baseline(str(tmp_path / 'conf' / contract.BASELINE_NAME),
                               {'surfaces': {'mcp shop': {'items': _s.items}}})
        assert contract.no_breaking_change(_s).expr.endswith('没读到：more than 100 pages of tools')

    def test_a_broken_contract_is_triaged_as_one(self, case, tmp_path):
        from ipandora.core.assertion import assert_all
        contract.save_baseline(str(tmp_path / 'conf' / contract.BASELINE_NAME),
                               {'surfaces': {'mcp shop': {'items': {'tool a': {}, 'tool b': {}}}}})
        with pytest.raises(AssertionError) as _raised:
            assert_all(contract.no_breaking_change(self.surface()))
        assert classify('t::c', 'failed', 'E   AssertionError: {}'.format(_raised.value)).category == Category.CONTRACT


class TestTheCommandLine:

    HELP = textwrap.dedent('''\
        usage: shop [-h] [--json] [--[no-]color] {orders,users} ...

        options:
          --json          print JSON
          --[no-]color    colour the output; use with --no-
                          pager when piping
          --limit N       at most N rows

        Commands:
          orders, o       list and show orders
          users           manage users

        Run shop COMMAND --help for more. See also --version.
        ''')

    def test_what_is_read_from_the_help(self):
        _s = cli.surface(cli.run([sys.executable, '-c', 'import sys; sys.stdout.write(sys.argv[1])', self.HELP]))
        # --help and --version are only in the prose here ("Run shop COMMAND --help"): not the tool's options (CR41)
        assert sorted(_s.items) == ['command o', 'command orders', 'command users', 'option --color', 'option --json',
                                    'option --limit', 'option --no-color']
        assert _s.notes == []

    def test_a_cobra_style_heading(self):
        _help = 'Usage:\n  shop [command]\n\nAvailable Commands:\n  completion  Generate completion\n  orders      Orders\n\nFlags:\n  -h, --help   help\n'
        _s = cli.surface(cli.run([sys.executable, '-c', 'import sys; sys.stdout.write(sys.argv[1])', _help]))
        assert sorted(_s.items) == ['command completion', 'command orders', 'option --help']

    def test_real_help_texts(self):
        # pip lists its commands under "Commands:"; json.tool wraps `--no-indent` across two lines
        _pip = cli.surface(cli.run([sys.executable, '-m', 'pip', '--help']))
        assert _pip.name == 'pip' and {'command install', 'command list', 'option --verbose'} <= set(_pip.items)
        # pip install's help mentions --hash, an option of requirements files: prose, not an option of the tool
        _install = cli.surface(cli.run([sys.executable, '-m', 'pip', 'install', '--help']))
        assert 'option --require-hashes' in _install.items and 'option --hash' not in _install.items
        _json = cli.surface(cli.run([sys.executable, '-m', 'json.tool', '--help']))
        assert 'option --no-indent' in _json.items and not any(_k.endswith('-') for _k in _json.items)

    def test_git_gives_its_long_options(self):
        import shutil
        if not shutil.which('git'):
            pytest.skip('no git here')
        _git = cli.surface(cli.run(['git', '--help']))
        # its subcommands are under headings like "start a working area": not read, and not guessed
        assert _git.name == 'git' and 'option --version' in _git.items and 'option --no-pager' in _git.items
        assert not any(_k.startswith('command ') for _k in _git.items)

    def test_named_after_the_program(self):
        assert cli.surface(cli.run([sys.executable, '-m', 'json.tool', '--help'])).name == 'json.tool'
        assert cli.surface(cli.run([sys.executable, '-c', 'pass']), name='shop').key == 'cli shop'

    def test_a_help_with_nothing_readable_says_so(self):
        _s = cli.surface(cli.run([sys.executable, '-c', 'print("usage: shop FILE")']))
        assert _s.items == {} and 'no long option and no subcommand' in _s.notes[0]

    def test_an_option_taken_away_breaks_the_contract(self, case, tmp_path):
        _run = [sys.executable, '-c', 'import sys; sys.stdout.write(sys.argv[1])']
        _before = cli.surface(cli.run(_run + [self.HELP]), name='shop')
        contract.save_baseline(str(tmp_path / 'conf' / contract.BASELINE_NAME),
                               {'surfaces': {'cli shop': {'items': _before.items}}})
        _after = cli.surface(cli.run(_run + [self.HELP.replace('--limit N', '--max N')]), name='shop')
        _c = contract.no_breaking_change(_after)
        assert not _c.ok and _c.name == '命令行工具 shop 的命令面'
        assert '破坏性：选项 --limit 没有了' in _c.expr and '兼容：选项 --max 新增' in _c.expr


class TestInTheRun:
    """Through run(), serial and parallel, and --update-baseline taking the surfaces from the artifacts."""

    def suite(self, tmp_path):
        _dir = tmp_path / 'suite'
        _dir.mkdir(exist_ok=True)
        (_dir / 'test_catalog.py').write_text(textwrap.dedent('''
            import os

            from ipandora.core import contract, mcptest
            from ipandora.core.assertion import assert_all

            CATALOG = {catalog!r}

            def test_the_catalog_keeps_its_contract():
                with mcptest.connect(CATALOG, timeout=20, env={{'CATALOG_VERSION': os.environ['CATALOG_VERSION']}}) as s:
                    assert_all(contract.no_breaking_change(mcptest.surface(s)))
        ''').format(catalog=CATALOG), encoding='utf-8')
        return str(_dir)

    def test_gap_then_baseline_then_broken(self, tmp_path, monkeypatch):
        pytest.importorskip('mcp')
        from ipandora.core.runner import run
        _suite = self.suite(tmp_path)
        monkeypatch.setenv('CATALOG_VERSION', '1')
        _first = run(_suite, quiet=True, baseline='', persist=False)
        [_case] = _first.cases
        assert _case.outcome == 'passed' and [_c['kind'] for _c in _case.checks] == [Kind.GAP]
        _path = contract.baseline_path()
        contract.save_baseline(_path, contract.updated_baseline(contract.load_baseline(_path), _first))
        assert sorted(contract.load_baseline(_path)['surfaces']['mcp catalog']['items'])[0] == 'prompt describe'
        _same = run(_suite, quiet=True, baseline='', persist=False)
        assert _same.cases[0].outcome == 'passed'
        monkeypatch.setenv('CATALOG_VERSION', '2')
        _serial = run(_suite, quiet=True, baseline='', persist=False)
        [_broken] = _serial.cases
        assert _broken.outcome == 'failed' and '破坏性：工具 retire 没有了' in _broken.message
        _parallel = run(_suite, quiet=True, baseline='', persist=False, workers=2)
        assert [_c['expr'] for _c in _parallel.cases[0].checks] == [_c['expr'] for _c in _broken.checks]
        # accepting version 2 takes its surface -- from the parallel run's artifacts as well
        assert contract.updated_baseline({}, _parallel) == {
            'surfaces': {'mcp catalog': dict(contract.updated_baseline({}, _serial)['surfaces']['mcp catalog'],
                                             **{'from': _parallel.cases[0].nodeid})}}

    def test_the_command_writes_the_baseline(self, tmp_path):
        pytest.importorskip('mcp')
        import subprocess
        _project = tmp_path / 'project'
        (_project / 'conf').mkdir(parents=True)
        _suite = self.suite(_project)
        _env = dict(os.environ, PYTHONPATH=os.path.join(os.path.dirname(os.path.dirname(HERE)), 'src'),
                    CATALOG_VERSION='1', IPANDORA_CONFIG_DIR=str(_project / 'conf'))

        def _ipandora(*args):
            return subprocess.run([sys.executable, '-c', 'import sys; from ipandora.run import command_line; '
                                   'sys.argv = ["ipandora"] + sys.argv[1:]; command_line()'] + list(args),
                                  cwd=str(_project), env=_env, capture_output=True, text=True, timeout=300)
        _r = _ipandora('run', _suite, '--update-baseline')
        assert '契约基准已更新' in _r.stdout, _r.stdout[-2000:] + _r.stderr[-2000:]
        _saved = json.loads((_project / 'conf' / contract.BASELINE_NAME).read_text(encoding='utf-8'))
        assert 'tool retire' in _saved['surfaces']['mcp catalog']['items']
        _env['CATALOG_VERSION'] = '2'
        _r = _ipandora('run', _suite)
        assert _r.returncode == 1 and '破坏性：工具 retire 没有了' in (_r.stdout + _r.stderr)
