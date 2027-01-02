# -*- coding: utf-8 -*-
"""
@File  : test_left_out.py
@Time  : 2026-12-31

A run that did not run everything says so, and who left it out (docs/design/decisions/37 §A2).

One line in pytest.ini, a hook in conftest.py, and a failing case is not there any more: exit 0, "all passed", and
"all cases count". What the command line leaves out is another matter: that is how a part of a suite is run.
"""
import json
import os
import re
import subprocess
import sys

import pytest

import ipandora
from ipandora.core.report import build, build_from_dict, merge, to_html, to_json
from ipandora.core.report.junit import to_junit
from ipandora.core.runner import inventory, left_out, plugin, progress, run, selection
from ipandora.core.runner.result import CaseResult, RunResult

SRC = os.path.dirname(os.path.dirname(os.path.abspath(ipandora.__file__)))
SMOKE, PAY, ORDER = 'tests/test_a.py::test_smoke', 'tests/test_a.py::test_pay', 'tests/order/test_b.py::test_order'

SILENT = '''def pytest_collection_modifyitems(items):
    items[:] = [i for i in items if 'pay' not in i.name]
'''
SAID = '''def pytest_collection_modifyitems(config, items):
    gone = [i for i in items if 'pay' in i.name]
    items[:] = [i for i in items if 'pay' not in i.name]
    config.hook.pytest_deselected(items=gone)
'''
SHARD = '''def pytest_addoption(parser):
    parser.addoption('--shard-of')

def pytest_collection_modifyitems(config, items):
    if config.getoption('--shard-of'):
        del items[1:]
'''


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Three cases in two files, with a baseline that holds all of them."""
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.setenv(plugin.LOCK_DIR_VAR, str(tmp_path / 'locks'))
    monkeypatch.delenv('PYTEST_ADDOPTS', raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'tests' / 'order').mkdir(parents=True)
    (tmp_path / 'tests' / 'test_a.py').write_text('def test_smoke():\n    assert 1 + 1 == 2\n\n\n'
                                                  'def test_pay():\n    assert 2 + 2 == 4\n', encoding='utf-8')
    (tmp_path / 'tests' / 'order' / 'test_b.py').write_text('def test_order():\n    assert 3 + 3 == 6\n', encoding='utf-8')
    (tmp_path / 'pytest.ini').write_text('[pytest]\n', encoding='utf-8')
    inventory.save(str(tmp_path / 'base.json'), inventory.build(_run('tests', baseline='')))
    return tmp_path


def _run(selector, *args, **kw):
    return run(selector, extra_args=args, persist=False, quiet=True, **dict({'baseline': 'base.json'}, **kw))


def _told(result):
    return [(_e['origin'], _e['where'], _e['by'], _e['kind'], sorted(_e['cases'])) for _e in result.left_out]


# who left it out -> what pytest.ini says, what tests/conftest.py says, and what the run tells of it
WAYS = {
    'addopts -k': ('addopts = -k smoke', '',
                   ('config', 'pytest.ini:2', 'addopts = -k smoke', 'case', [ORDER, PAY])),
    'addopts -m': ('addopts = -m "not a and not b"\nmarkers =\n    a\n    b', 'import pytest\n\n'
                   'def pytest_itemcollected(item):\n    if item.name == "test_pay":\n'
                   '        item.add_marker(pytest.mark.a)\n',
                   ('config', 'pytest.ini:2', 'addopts = -m not a and not b', 'case', [PAY])),
    'addopts --deselect': ('addopts = --deselect ' + PAY, '',
                           ('config', 'pytest.ini:2', 'addopts = --deselect ' + PAY, 'case', [PAY])),
    'addopts --ignore': ('addopts = --ignore=tests/order', '',
                         ('config', 'pytest.ini:2', 'addopts = --ignore tests/order', 'file', ['tests/order/test_b.py'])),
    'addopts --ignore-glob': ('addopts = --ignore-glob=tests/*/test_b*', '',
                              ('config', 'pytest.ini:2', 'addopts = --ignore-glob tests/*/test_b*', 'file',
                               ['tests/order/test_b.py'])),
    'python_functions': ('# only these\npython_functions = test_smoke*', '',
                         ('config', 'pytest.ini:3', 'python_functions = test_smoke*', 'case', [ORDER, PAY])),
    'python_files': ('python_files = test_a.py', '',
                     ('config', 'pytest.ini:2', 'python_files = test_a.py', 'file', ['tests/order/test_b.py'])),
    'norecursedirs': ('norecursedirs = order', '',
                      ('config', 'pytest.ini:2', 'norecursedirs = order', 'file', ['tests/order/test_b.py'])),
    'conftest drops them': ('', SILENT, ('code', 'tests/conftest.py:1', 'pytest_collection_modifyitems', 'case', [PAY])),
    'conftest says it drops them': ('', SAID, ('code', 'tests/conftest.py:4', 'pytest_collection_modifyitems', 'case',
                                               [PAY])),
    'conftest makes none of them': ('', 'def pytest_pycollect_makeitem(name):\n    return [] if name == "test_pay" else None\n',
                                    ('code', 'tests/conftest.py:1', 'pytest_pycollect_makeitem', 'case', [PAY])),
    'collect_ignore': ('', 'collect_ignore = ["order"]\n',
                       ('code', 'tests/conftest.py', 'collect_ignore', 'file', ['tests/order/test_b.py'])),
    'conftest ignores it': ('', 'def pytest_ignore_collect(collection_path):\n'
                                '    return True if collection_path.name == "test_b.py" else None\n',
                            ('code', 'tests/conftest.py', 'pytest_ignore_collect', 'file', ['tests/order/test_b.py'])),
    'norecursedirs, a path': ('norecursedirs = tests/order', '',
                              ('config', 'pytest.ini:2', 'norecursedirs = tests/order', 'file', ['tests/order/test_b.py'])),
    'conftest drops them last': ('', 'def pytest_collection_finish(session):\n'
                                     '    session.items[:] = [i for i in session.items if "pay" not in i.name]\n',
                                 ('code', 'tests/conftest.py:1', 'pytest_collection_finish', 'case', [PAY])),
    'conftest sets -k': ('', 'def pytest_collection(session):\n    session.config.option.keyword = "smoke"\n',
                         ('code', 'conftest.py', '-k smoke', 'case', [ORDER, PAY])),
}


@pytest.mark.parametrize('way', sorted(WAYS))
def test_what_the_repository_leaves_out(project, way):
    _ini, _conftest, _expected = WAYS[way]
    (project / 'pytest.ini').write_text('[pytest]\n' + _ini + '\n', encoding='utf-8')
    if _conftest:
        (project / 'tests' / 'conftest.py').write_text(_conftest, encoding='utf-8')
    _result = _run('tests')
    assert _told(_result) == [_expected]
    assert _result.ok and not _result.narrowed and _result.exit_code == 0
    # the baseline has them, the run was to run them, and they are not there: weaker, whoever left them out
    _gone = [_n for _n in (ORDER, PAY) if _n in _expected[4] or _n.split('::')[0] in _expected[4]]
    assert [(_c['kind'], _c['nodeid']) for _c in _result.weakened] == [('deleted', _n) for _n in _gone]
    assert all(_expected[2] in _c['before'] for _c in _result.weakened)

    _report = build(_result)
    _count = '{} {}'.format(len(_expected[4]), '条用例' if _expected[3] == 'case' else '个测试文件')
    assert '另有 {}没有运行，不是命令行上选的（{}  {}）'.format(_count, *_expected[1:3]) in _report.verdict['sentence']
    assert _report.pass_rate_note == '另有 {}没有运行'.format(_count)
    assert _report.verdict['releasable']                       # said, and gated by --fail-on-weakened
    # without a baseline there is nothing it is weaker than: a pass, that says what it passed without
    _alone = build(_run('tests', baseline=''))
    assert _alone.verdict['status'] == 'pass' and _count in _alone.verdict['sentence']


class TestTheCommandLine:
    """How a part of a suite is run: the conclusion and the exit code are what they were."""

    @pytest.mark.parametrize('selector,args,by', [
        ('smoke', (), '-k smoke'), ('tests', ('-k', 'smoke'), '-k smoke'), ('tests', ('-ksmoke',), '-k smoke'),
        ('tests', ('--deselect', PAY, '--deselect', ORDER), None), ('tests', ('-o', 'python_functions=test_smoke'),
                                                                    '-o python_functions = test_smoke')])
    def test_a_selection_is_a_number(self, project, selector, args, by):
        _result = _run(selector, *args)
        assert {_e['origin'] for _e in _result.left_out} == {'command'} and _result.narrowed
        assert by is None or [_e['by'] for _e in _result.left_out] == [by]
        assert left_out.count(_result.left_out) == 2
        _report = build(_result)
        assert _report.verdict == {'status': 'pass', 'label': '可以放行', 'releasable': True, 'reasons': [],
                                   'sentence': '1 条用例全部通过，判定没有比基线弱。'}
        assert _report.set_aside == [] and _report.pass_rate_note == '另有 2 条用例没有运行'
        assert not _result.weakened and _result.headline() == '1 passed'
        assert 'left_out' not in _result.summary() and _result.summary()['not_selected'] == 2

    def test_it_goes_before_the_configuration(self, project):
        (project / 'pytest.ini').write_text('[pytest]\naddopts = -k order\n', encoding='utf-8')
        assert _told(_run('tests', '-k', 'smoke'))[0][:3] == ('command', '', '-k smoke')

    @pytest.mark.parametrize('selector', ['tests/test_a.py', 'tests/test_a.py::test_smoke', 'tests/order'])
    def test_a_path_leaves_nothing_out(self, project, selector):
        """The file beside the one asked for is not left out, whatever the configuration makes of it."""
        (project / 'pytest.ini').write_text('[pytest]\npython_files = nothing.py\n', encoding='utf-8')
        (project / 'tests' / 'conftest.py').write_text('collect_ignore = ["test_z.py"]\n', encoding='utf-8')
        (project / 'tests' / 'test_z.py').write_text('def test_z():\n    assert 1 + 1 == 2\n', encoding='utf-8')
        _result = _run(selector)
        if selector == 'tests/order':
            assert _told(_result) == [('config', 'pytest.ini:2', 'python_files = nothing.py', 'file',
                                       ['tests/order/test_b.py'])]
        else:
            assert _told(_result) == [] and _result.ok and not _result.weakened

    def test_of_one_node_nothing_beside_it(self, project):
        (project / 'pytest.ini').write_text('[pytest]\npython_functions = test_smoke\n', encoding='utf-8')
        assert _told(_run(SMOKE)) == []
        assert _told(_run('tests/test_a.py'))[0][4] == [PAY]

    def test_an_option_of_the_projects_own(self, project):
        """A conftest.py that goes by an option does what the one who gave it asked for: sharding, most often."""
        (project / 'tests' / 'conftest.py').write_text(SHARD, encoding='utf-8')
        _result = _run('tests', '--shard-of=3')
        assert _told(_result) == [('command', 'tests/conftest.py:4', 'pytest_collection_modifyitems（--shard-of）', 'case',
                                   [PAY, SMOKE] if ORDER == _result.cases[0].nodeid else [ORDER, PAY])]
        assert _result.narrowed and not _result.weakened
        assert _run('tests').left_out == []

    def test_when_the_configuration_was_first(self, project):
        """It dropped what `-k` would have: `-k` leaves nothing out, and nobody's suite got weaker."""
        (project / 'pytest.ini').write_text('[pytest]\npython_functions = test_smoke\n', encoding='utf-8')
        _result = _run('tests', '-k', 'smoke')
        assert [_e['origin'] for _e in _result.left_out] == ['config'] and _result.narrowed and not _result.weakened
        assert len(_run('tests').weakened) == 2

    def test_an_option_a_hook_does_not_know(self, project):
        (project / 'tests' / 'conftest.py').write_text(SILENT, encoding='utf-8')
        assert _run('tests', '--maxfail=3', '-q', 'tests/test_a.py').left_out[0]['origin'] == 'code'

    def test_the_environment_is_not_the_repository(self, project, monkeypatch):
        """Said, for it is easily forgotten, and nobody's suite got weaker."""
        monkeypatch.setenv('PYTEST_ADDOPTS', '-k smoke')
        _result = _run('tests')
        assert _told(_result) == [('environment', 'PYTEST_ADDOPTS', '-k smoke', 'case', [ORDER, PAY])]
        assert _result.narrowed and not _result.weakened
        assert '另有 2 条用例没有运行，不是命令行上选的（PYTEST_ADDOPTS  -k smoke）' in build(_result).verdict['sentence']


class TestWhoDidIt:
    """By a hook, whose option decides it."""

    PLUGIN = '''def pytest_addoption(parser):
    parser.addoption('--parts')


def pytest_collection_modifyitems(config, items):
    config.hook.pytest_deselected(items=items[1:])
    del items[1:]
'''

    def _install(self, project, monkeypatch, name, body):
        _dir = project / 'site-packages' / name
        _dir.mkdir(parents=True)
        (_dir / 'plugin.py').write_text(body, encoding='utf-8')
        monkeypatch.syspath_prepend(str(project / 'site-packages'))
        return '{}.plugin'.format(name)

    def test_an_installed_plugin(self, project, monkeypatch):
        """It was given an option, or it acts of its own accord."""
        (project / 'pytest.ini').write_text(
            '[pytest]\naddopts = -p ' + self._install(project, monkeypatch, 'left_out_parts', self.PLUGIN) + '\n', encoding='utf-8')
        assert _told(_run('tests/test_a.py')) == [
            ('code', 'left_out_parts/plugin.py:6', 'pytest_collection_modifyitems', 'case', [PAY])]
        _result = _run('tests/test_a.py', '--parts', '2')
        assert _told(_result) == [
            ('command', 'left_out_parts/plugin.py:6', 'pytest_collection_modifyitems（--parts）', 'case', [PAY])]
        assert _result.narrowed

    def test_an_override_in_the_environment(self, project, monkeypatch):
        monkeypatch.setenv('PYTEST_ADDOPTS', '-o "python_functions=test_smoke test_order"')
        assert _told(_run('tests')) == [('environment', 'PYTEST_ADDOPTS', '-o python_functions = test_smoke test_order',
                                         'case', [PAY])]
        assert _run('tests', '-o', 'python_functions=test_smoke').left_out[0]['where'] == ''

    def test_of_a_package_given_by_its_name(self, project):
        """No path to compare with: what was left out of it is said."""
        (project / 'left_out_package').mkdir()
        (project / 'left_out_package' / '__init__.py').write_text('', encoding='utf-8')
        (project / 'tests' / 'test_a.py').rename(project / 'left_out_package' / 'test_a.py')
        (project / 'pytest.ini').write_text('[pytest]\npythonpath = .\npython_functions = test_smoke\n', encoding='utf-8')
        _result = _run('', '--pyargs', 'left_out_package.test_a')
        assert _told(_result)[0][4] == ['left_out_package/test_a.py::test_pay'] and _result.scope == []

    def test_a_configuration_with_other_sections(self, project):
        (project / 'pytest.ini').unlink()
        (project / 'tox.ini').write_text('[tox]\naddopts = no\n\n  [no section]\n[pytest]\n# addopts = -k no\n'
                                         'python_files = test_a.py test_*.py\naddopts = -k smoke\n', encoding='utf-8')
        assert _told(_run('tests'))[0][:3] == ('config', 'tox.ini:8', 'addopts = -k smoke')

    def test_a_conftest_that_writes_the_environment(self, project, monkeypatch):
        """It cannot pass for whoever started the run."""
        monkeypatch.setenv('PYTEST_ADDOPTS', '')
        (project / 'tests' / 'conftest.py').write_text(
            'import os\n\nos.environ["PYTEST_ADDOPTS"] = "-k smoke"\n\n\ndef pytest_collection(session):\n'
            '    session.config.option.keyword = "smoke"\n', encoding='utf-8')
        _result = _run('tests')
        assert _told(_result)[0][0] == 'code' and len(_result.weakened) == 2

    def test_an_option_in_the_environment(self, project, monkeypatch):
        (project / 'tests' / 'conftest.py').write_text(SHARD, encoding='utf-8')
        monkeypatch.setenv('PYTEST_ADDOPTS', '-q --shard-of=3')
        assert _told(_run('tests/test_a.py')) == [
            ('environment', 'tests/conftest.py:4', 'pytest_collection_modifyitems（--shard-of）', 'case', [PAY])]

    @pytest.mark.parametrize('asked,origin', [('shard_of', 'command'), ('--shard-of', 'command'), ('shard_off', 'code'),
                                              ('no-shard-of', 'code'), ('ashard-of', 'code')])
    def test_the_name_of_the_option(self, project, asked, origin):
        (project / 'conftest.py').write_text("def pytest_addoption(parser):\n    parser.addoption('--shard-of')\n",
                                             encoding='utf-8')
        (project / 'tests' / 'conftest.py').write_text(
            'def pytest_collection_modifyitems(config, items):\n    config.getoption({!r}, None)\n    del items[1:]\n'
            .format(asked), encoding='utf-8')
        # one that takes a value with a `=` in it, after one that is no option at all
        assert _run('tests/test_a.py', '-q', '--shard-of=a=b').left_out[0]['origin'] == origin

    def test_one_of_two(self, project):
        (project / 'conftest.py').write_text(SHARD, encoding='utf-8')
        (project / 'tests' / 'conftest.py').write_text(SILENT, encoding='utf-8')
        assert _told(_run('tests')) == [('code', 'conftest.py:4、tests/conftest.py:1', 'pytest_collection_modifyitems',
                                         'case', [PAY])]
        assert _run('tests', '--shard-of=1').left_out[0]['by'] == 'pytest_collection_modifyitems（--shard-of）'

    def test_a_plugin_that_ignores_files(self, project, monkeypatch):
        """No conftest.py to name. One above the project's root is not asked."""
        _name = self._install(project, monkeypatch, 'left_out_ignores',
                              'def pytest_ignore_collect(collection_path):\n'
                              '    return True if collection_path.name == "order" else None\n')
        _root = project / 'inner'
        _root.mkdir()
        (project / 'tests').rename(_root / 'tests')
        (_root / 'pytest.ini').write_text('[pytest]\naddopts = -p ' + _name + '\n', encoding='utf-8')
        (project / 'conftest.py').write_text('collect_ignore = ["nothing"]\n', encoding='utf-8')
        monkeypatch.chdir(_root)
        assert _told(_run('tests', baseline='')) == [
            ('code', 'left_out_ignores/plugin.py:1', 'pytest_ignore_collect', 'file', ['tests/order/test_b.py'])]

    def test_what_is_in_a_directory(self, project):
        """Test files, by pytest's names or the project's own, and not in what pytest never looks into."""
        (project / 'pytest.ini').write_text('[pytest]\npython_files = check_*.py test_*.py\nnorecursedirs = order\n',
                                            encoding='utf-8')
        _order = project / 'tests' / 'order'
        (_order / 'node_modules').mkdir()
        (_order / 'deep').mkdir()
        for _file in ('check_c.py', 'helper.py', 'test_notes.txt', 'd_test.py', 'node_modules/test_n.py', 'deep/test_e.py'):
            (_order / _file).write_text('', encoding='utf-8')
        assert _told(_run('tests', baseline='')) == [
            ('config', 'pytest.ini:3', 'norecursedirs = order', 'file',
             ['tests/order/check_c.py', 'tests/order/d_test.py', 'tests/order/deep/test_e.py', 'tests/order/test_b.py'])]

    def test_two_directories_on_the_command_line(self, project):
        (project / 'pytest.ini').write_text('[pytest]\naddopts = --ignore=tests/nothing --ignore-glob=*/order\n',
                                            encoding='utf-8')
        assert _told(_run('tests'))[0][:3] == ('config', 'pytest.ini:2', 'addopts = --ignore-glob */order')
        assert _told(_run('tests', '--ignore=tests/order'))[0][:3] == ('command', '', '--ignore tests/order')

    def test_a_directory_too_big_to_search(self, project, monkeypatch):
        monkeypatch.setattr(selection, 'FILES_LOOKED_AT', 1)
        for _dir in 'abc':
            (project / 'big' / _dir).mkdir(parents=True)
            (project / 'big' / _dir / 'test_x.py').write_text('', encoding='utf-8')
        assert len(selection.Watcher._tests_in(str(project / 'big'))) == 2


class TestTheSameNameTwice:
    """Python keeps the last one, and the first is not a case any more."""

    TWICE = ('def test_pay():\n    assert 1 + 1 == 2\n\n\ndef test_other():\n    assert 1 + 1 == 2\n\n\n'
             'def test_pay():\n    assert 2 + 2 == 4\n')

    def test_it_is_said(self, project):
        (project / 'tests' / 'test_a.py').write_text(self.TWICE, encoding='utf-8')
        _result = _run('tests', baseline='')
        assert _told(_result) == [('code', 'tests/test_a.py:1', selection.SAME_NAME, 'case', [PAY + '（第 1 行）'])]
        assert len(_result.cases) == 3 and '另有 1 条用例没有运行' in build(_result).verdict['sentence']
        assert _told(_run('tests/test_a.py::test_other', baseline='')) == []
        assert len(_told(_run(PAY, baseline=''))) == 1
        # a shard ran the one that is left, not this one
        _shard = json.loads(to_json(build(_result)))
        assert left_out.count(merge([_shard, dict(_shard, run_id='other')]).left_out) == 1

    @pytest.mark.parametrize('source,expected', [
        (TWICE, [(1, ['test_pay'])]),
        ('class TestA:\n    async def test_x(self): pass\n    def helper(self): pass\n    def test_x(self): pass\n'
         '    def test_x(self): pass\n', [(2, ['TestA', 'test_x']), (4, ['TestA', 'test_x'])]),
        ('class TestA:\n    def test_x(self): pass\n\nclass TestB:\n    def test_x(self): pass\n', []),
        ('if True:\n    def test_x(): pass\nelse:\n    def test_x(): pass\n', []),
        ('def helper(): pass\ndef helper(): pass\n', []), ('def test_x(): pass\ndef test_x(:\n', []), ('', [])])
    def test_what_counts(self, source, expected):
        assert selection.overwritten(source) == expected


class TestNoFalseAlarm:

    def test_a_plain_suite(self, project):
        _result = _run('tests')
        assert _result.left_out == [] and build(_result).pass_rate_note == '所有用例都计入分母'

    def test_what_is_no_test(self, project):
        (project / 'pytest.ini').write_text('[pytest]\npython_functions = test_*\npython_classes = Test*\n'
                                            'norecursedirs = data build\n', encoding='utf-8')
        for _dir in ('data', 'node_modules', '.hidden', 'env'):
            (project / 'tests' / _dir).mkdir()
        (project / 'tests' / 'data' / 'helper.py').write_text('', encoding='utf-8')
        (project / 'tests' / 'node_modules' / 'test_c.py').write_text('', encoding='utf-8')
        (project / 'tests' / '.hidden' / 'test_c.py').write_text('', encoding='utf-8')
        (project / 'tests' / 'env' / 'pyvenv.cfg').write_text('', encoding='utf-8')
        (project / 'tests' / 'env' / 'test_c.py').write_text('', encoding='utf-8')
        (project / 'tests' / 'test_c.py').write_text(
            'import pytest\n\ntest_data = [1]\ntesting = "x"\n\n\n@pytest.fixture\ndef test_client():\n    return 1\n\n\n'
            'class TestHelper:\n    __test__ = False\n\n    def test_not_one(self):\n        assert False\n\n\n'
            'class TestData:\n    value = 1\n\n\ndef test_c(test_client):\n    assert test_client == 1\n', encoding='utf-8')
        assert _told(_run('tests', baseline='')) == []

    def test_a_hook_that_only_sorts(self, project):
        (project / 'tests' / 'conftest.py').write_text(
            'def pytest_collection_modifyitems(items):\n    items.reverse()\n', encoding='utf-8')
        assert _run('tests').left_out == []

    def test_flaky_ones_left_out_by_request(self, project):
        (project / 'tests' / 'test_a.py').write_text(
            'import pytest\n\n\ndef test_smoke():\n    assert 1 + 1 == 2\n\n\n@pytest.mark.flaky(reason="slow box")\n'
            'def test_pay():\n    assert 2 + 2 == 4\n', encoding='utf-8')
        _result = _run('tests', exclude_flaky=True)
        assert _told(_result) == [('command', '', '--exclude-flaky', 'case', [PAY])]
        assert not _result.narrowed and _result.deselected == [PAY]
        assert build(_result).pass_rate_note == '另有 1 条用例没有运行' and build(_result).set_aside == []


class TestMore:

    def test_classes(self, project):
        (project / 'pytest.ini').write_text('[pytest]\npython_classes = Check*\n', encoding='utf-8')
        (project / 'tests' / 'test_a.py').write_text(
            'class TestPay:\n    def test_one(self):\n        assert 1 + 1 == 2\n\n    def test_two(self):\n'
            '        assert 1 + 1 == 2\n\n    @staticmethod\n    def test_three():\n        assert 1 + 1 == 2\n\n    def helper(self):\n        pass\n', encoding='utf-8')
        assert _told(_run('tests', baseline='')) == [
            ('config', 'pytest.ini:2', 'python_classes = Check*', 'case',
             ['tests/test_a.py::TestPay::test_one', 'tests/test_a.py::TestPay::test_three',
              'tests/test_a.py::TestPay::test_two'])]
        (project / 'pytest.ini').write_text('[pytest]\npython_functions = check_*\n', encoding='utf-8')
        # by its own name, and pytest does not find it: here is why
        assert _told(_run('tests/test_a.py::TestPay::test_one', baseline=''))[0][4] == ['tests/test_a.py::TestPay::test_one']
        for _asked in ('tests/test_a.py', 'tests/test_a.py::TestPay'):
            assert sorted(_told(_run(_asked, baseline=''))[0][4]) == [
                'tests/test_a.py::TestPay::test_one', 'tests/test_a.py::TestPay::test_three',
                'tests/test_a.py::TestPay::test_two']

    def test_a_file_that_skips_itself(self, project):
        _file = project / 'tests' / 'order' / 'test_b.py'
        _file.write_text('import pytest\n\npytest.skip("no gateway here", allow_module_level=True)\n\n\n'
                         'def test_order():\n    assert 3 + 3 == 6\n', encoding='utf-8')
        _result = _run('tests')
        assert _told(_result) == [('skip', '', 'no gateway here', 'file', ['tests/order/test_b.py'])]
        assert '测试文件自己写了跳过  「no gateway here」' in build(_result).verdict['sentence']
        assert [_c['nodeid'] for _c in _result.weakened] == [ORDER]

    def test_testpaths_is_not_the_scope(self, project):
        """Made smaller, it leaves cases out: the baseline has them, and `ipandora run` without a path was to run all."""
        (project / 'pytest.ini').write_text('[pytest]\ntestpaths = tests/order\n', encoding='utf-8')
        _result = _run('')
        assert _result.scope == ['.'] and [_c.nodeid for _c in _result.cases] == [ORDER]
        assert [_c['nodeid'] for _c in _result.weakened] == [PAY, SMOKE]

    def test_all_of_them(self, project):
        (project / 'pytest.ini').write_text('[pytest]\naddopts = -k nothing_like_it\n', encoding='utf-8')
        _result = _run('tests')
        assert not _result.ok and _result.collect_error and left_out.count(_result.left_out) == 3
        assert _result.summary()['left_out'][0]['where'] == 'pytest.ini:2'
        assert build(_result).verdict['sentence'].endswith(
            '；另有 3 条用例没有运行，不是命令行上选的（pytest.ini:2  addopts = -k nothing_like_it）。')

    def test_in_pyproject(self, project):
        (project / 'pytest.ini').unlink()
        (project / 'pyproject.toml').write_text(
            '[tool.other]\naddopts = "x"\n\n[tool.pytest.ini_options]\naddopts = "-k smoke"\n', encoding='utf-8')
        assert _told(_run('tests'))[0][:3] == ('config', 'pyproject.toml:5', 'addopts = -k smoke')

    def test_in_parallel_it_is_the_same(self, project):
        pytest.importorskip('xdist')
        (project / 'pytest.ini').write_text('[pytest]\npython_functions = test_smoke test_order\n', encoding='utf-8')
        (project / 'tests' / 'conftest.py').write_text(SILENT.replace('pay', 'order'), encoding='utf-8')
        _serial, _parallel = _run('tests'), _run('tests', workers=2)
        assert _told(_serial) == _told(_parallel) and len(_serial.left_out) == 2
        assert _serial.weakened == _parallel.weakened and len(_serial.weakened) == 2
        assert _run('tests', '-k', 'smoke', workers=2).narrowed


class TestTheBaseline:

    def test_a_part_of_the_suite_is_held_to_its_part(self, project):
        """`ipandora run tests/order` knows nothing about tests/test_a.py, and all about tests/order."""
        (project / 'tests' / 'order' / 'test_c.py').write_text('def test_c():\n    assert 1 + 1 == 2\n', encoding='utf-8')
        inventory.save('base.json', inventory.build(_run('tests', baseline='')))
        assert _run('tests/order').weakened == []
        (project / 'tests' / 'order' / 'test_b.py').unlink()
        _part = _run('tests/order')
        assert [(_c['kind'], _c['nodeid'], _c['before']) for _c in _part.weakened] == [('deleted', ORDER, '用例不见了')]
        assert _run('tests/test_a.py').weakened == []
        # accepted, it is gone from the baseline, and the rest of it stays
        _new = inventory.updated(inventory.load('base.json'), _part)
        assert sorted(_new['cases']) == ['tests/order/test_c.py::test_c', PAY, SMOKE]

    def test_a_file_that_cannot_be_imported(self, project):
        """Nothing ran, and no case is gone: "3 用例删除" sent people looking for who removed them."""
        (project / 'tests' / 'order' / 'test_b.py').write_text('import nothing_of_this_name\n', encoding='utf-8')
        _result = _run('tests')
        assert _result.collect_error and not _result.ok and _result.weakened == []

    def test_from_a_directory_below(self, project, monkeypatch):
        """The same empty selector, and another part of the suite."""
        inventory.save('base.json', inventory.build(_run('', baseline='')))
        monkeypatch.chdir(project / 'tests' / 'order')
        _result = run('', persist=False, quiet=True, baseline=str(project / 'base.json'))
        assert _result.scope == ['tests/order'] and _result.weakened == []

    def _result(self, *names, **kw):
        return RunResult(run_id='r', cases=[CaseResult(_n, 'passed') for _n in names], **kw)

    BASE = {'selector': 'tests', 'cases': {_n: {'state': 'passed', 'claims': ['c']} for _n in (SMOKE, PAY, ORDER)}}

    @pytest.mark.parametrize('kw,expected', [
        (dict(scope=['.']), {SMOKE, PAY, ORDER}), (dict(scope=['tests/order']), {ORDER}),
        (dict(scope=['tests/test_a.py::test_pay']), {PAY}), (dict(scope=['tests/test_a.py', 'tests/order']),
                                                             {SMOKE, PAY, ORDER}),
        (dict(scope=['tests/ord']), set()), (dict(scope=['.'], narrowed=True), set()),
        (dict(scope=['.'], unfinished={'why': 'w'}), set()), (dict(selector='tests'), {SMOKE, PAY, ORDER}),
        (dict(selector='tests/order'), set())])
    def test_what_a_run_covers(self, kw, expected):
        assert inventory.covered(self.BASE, self._result(SMOKE, **kw)) == expected
        assert inventory.full_scope_of(self.BASE, self._result(SMOKE, **kw)) == (len(expected) == 3)

    def test_names_from_another_root(self):
        """Without one case in common the names may not start at the same directory: only the selector tells."""
        assert inventory.covered(self.BASE, self._result('test_a.py::test_smoke', scope=['.'])) == set()
        assert len(inventory.covered(self.BASE, self._result('x.py::a', scope=['.'], selector='tests'))) == 3


def test_whose_hook_it_is_on_every_pytest(request):
    """On pytest 7.4 `config.hook` is a proxy whose hooks do not say who implements them: the run ended with an error (CR101)."""
    from types import SimpleNamespace
    _config = SimpleNamespace(pluginmanager=request.config.pluginmanager, rootpath=request.config.rootpath)
    assert isinstance(selection.whose(_config, 'pytest_ignore_collect', 'pytest_runtest_setup'), str)


INVOCATION_DIR = next(_n for _n in dir(pytest.Config.ArgsSource) if _n.endswith('_DIR'))    # pytest 7.4 spells it INCOVATION_DIR


class TestTheScope:

    def _config(self, root, *args, cwd='', source='ARGS', ini='pytest.ini'):
        class _Config:
            ArgsSource = pytest.Config.ArgsSource
            args_source = getattr(ArgsSource, source)
            rootpath, inipath = root, root / ini if ini else None

            class invocation_params:
                dir = root / cwd
        _Config.args = list(args)
        return _Config

    @pytest.mark.parametrize('args,kw,expected', [
        (['tests'], {}, ['tests']), (['.'], {}, ['.']), ([SMOKE, 'tests/order'], {}, [SMOKE, 'tests/order']),
        (['test_b.py::TestA::test_b'], {'cwd': 'tests/order'}, ['tests/order/test_b.py::TestA::test_b']),
        (['tests/order'], {'source': 'TESTPATHS'}, ['.']), ([], {'source': INVOCATION_DIR, 'cwd': 'tests'}, ['tests']),
        (['a.package'], {}, []), (['tests', 'a.package'], {}, []), (['..'], {}, []), (['tests'], {'ini': ''}, [])])
    def test_as_the_cases_are_named(self, project, args, kw, expected):
        assert selection.scope(self._config(project, *args, **kw)) == expected

    @pytest.mark.parametrize('given', [['--rootdir=x'], ['-q', '--rootdir', 'x']])
    def test_with_a_root_of_its_own(self, project, given):
        assert selection.scope(self._config(project, 'tests'), given) == []
        assert selection.scope(self._config(project, 'tests'), ['-q', '-k', 'x']) == ['tests']


class TestTheEntries:

    def test_the_command_line_keeps_a_few_names_and_the_rest_all(self):
        _names = ['t.py::test_{}'.format(_i) for _i in range(21)]
        for _origin in (left_out.COMMAND, left_out.ENVIRONMENT):
            assert left_out.entry('b', 'w', _origin, left_out.CASE, _names) == {
                'by': 'b', 'where': 'w', 'origin': _origin, 'kind': 'case', 'count': 21, 'cases': _names[:20]}
        for _origin in (left_out.CONFIG, left_out.CODE, left_out.SKIP):
            assert left_out.entry('b', 'w', _origin, left_out.CASE, _names)['cases'] == _names

    def test_in_words(self):
        _entries = [left_out.entry('-k x', '', left_out.COMMAND, left_out.CASE, ['a', 'b']),
                    left_out.entry('no driver', '', left_out.SKIP, left_out.FILE, ['f.py'])]
        assert left_out.amount(_entries) == '2 条用例、1 个测试文件' and left_out.amount([]) == ''
        assert [left_out.who(_e) for _e in _entries] == ['命令行  -k x', '测试文件自己写了跳过  「no driver」']
        assert left_out.who({'by': 'x'}) == 'x' and left_out.count([{'kind': 'case'}]) == 0

    def test_a_case_by_its_name_or_what_it_is_part_of(self):
        _entries = [left_out.entry('x', 'w', left_out.CONFIG, left_out.CASE, ['t.py::test_a', 'u.py::TestU'])]
        for _node in ('t.py::test_a', 't.py::test_a[1]', 'u.py::TestU::test_b'):
            assert left_out.by_whom(_node, _entries) == 'w  x'
        for _node in ('t.py::test_ab', 't.py::test', 'u.py::TestU2::test_b'):
            assert left_out.by_whom(_node, _entries) == ''
        assert left_out.covers(['t.py::test_a'], 't.py::test_a[1]') and not left_out.covers(['t.py::test_a'], 't.py::test_ab')


class TestWhereItIsRead:

    ENTRIES = [left_out.entry('addopts = -k {}'.format(_i), 'pytest.ini:2', left_out.CONFIG, left_out.CASE,
                              ['t.py::test_{}_{}'.format(_i, _j) for _j in range(25)]) for _i in range(6)]

    def _report(self, entries=None, **kw):
        return build(RunResult(run_id='r', cases=[CaseResult('t.py::a', 'passed', checks=[{'ok': True, 'claim': 'c'}])],
                               left_out=self.ENTRIES if entries is None else entries, **kw))

    def test_the_page(self):
        _html = to_html(self._report())
        assert '没有运行 · 150' in _html and 'pytest.ini:2  addopts = -k 0' in _html
        assert 't.py::test_0_19' in _html and 't.py::test_0_20' not in _html and '共 25，完整列表在 report.json 里' in _html
        assert 'id="attention"' in _html and 'id="attention"' not in to_html(self._report([]))
        _asked = [left_out.entry('-k x', '', left_out.COMMAND, left_out.CASE, ['t.py::b'])]
        assert 'id="attention"' not in to_html(self._report(_asked))

    def test_the_terminal(self):
        from ipandora.run.summary import left_out_lines
        _asked = left_out.entry('-k x', '', left_out.COMMAND, left_out.CASE, ['t.py::b', 't.py::c'])
        _file = left_out.entry('collect_ignore', 'conftest.py', left_out.CODE, left_out.FILE, ['t2.py'])
        assert left_out_lines(self._report([]), True) == []
        assert left_out_lines(self._report([_asked]), True) == ['  共有 3 条用例，运行了 1 条；命令行筛掉 2 条用例']
        assert left_out_lines(self._report([_asked, _file]), True) == [
            '  共有 3 条用例，运行了 1 条；命令行筛掉 2 条用例；需要看：另有 1 个测试文件没有运行，不是命令行上选的',
            '    1 个测试文件  conftest.py collect_ignore', '      t2.py']
        _lines = left_out_lines(self._report(), True)
        assert _lines[0] == '  共有 151 条用例，运行了 1 条；需要看：另有 150 条用例没有运行，不是命令行上选的'
        assert _lines[2:6] == ['      t.py::test_0_0', '      t.py::test_0_1', '      t.py::test_0_2',
                               '      … 共 25，其余在报告里'] and _lines[-1] == '    … 共 6 处，其余在报告里'
        assert left_out_lines(self._report(), False)[-1] == '    … 共 6 处'

    def test_the_first_line_names_one_and_counts_the_rest(self):
        assert '（pytest.ini:2  addopts = -k 0 等 6 处）' in self._report().verdict['sentence']
        assert self._report().verdict['reasons'] == [{'kind': 'left_out', 'count': 150, 'files': 0}]

    def test_beside_a_failure(self):
        _report = build(RunResult(run_id='r', cases=[CaseResult('t.py::a', 'failed')], left_out=self.ENTRIES[:1]))
        assert _report.verdict['status'] == 'fail'
        assert re.fullmatch('1 条用例失败.*；另有 25 条用例没有运行，.*', _report.verdict['sentence'])

    def test_what_an_agent_reads(self):
        _out = RunResult(run_id='r', cases=[CaseResult('t.py::a', 'passed', checks=[{'ok': True}])],
                         left_out=self.ENTRIES[:1] + [left_out.entry('x', 'c.py', 'code', 'file', ['t2.py'])]).summary()
        assert _out['summary'] == '1 passed, 25 cases and 1 test files left out, not by the command line'
        assert _out['left_out'] == [
            {'by': 'addopts = -k 0', 'where': 'pytest.ini:2', 'count': 25, 'what': 'cases',
             'first': ['t.py::test_0_0', 't.py::test_0_1', 't.py::test_0_2']},
            {'by': 'x', 'where': 'c.py', 'count': 1, 'what': 'test files', 'first': ['t2.py']}]
        assert _out['left_out_hint'] and 'not_selected' not in _out

    def test_junit(self):
        _asked = left_out.entry('-k x', '', left_out.COMMAND, left_out.CASE, ['t.py::b'])
        _xml = to_junit(self._report(self.ENTRIES[:1] + [_asked]))
        assert '<property name="ipandora.left_out" value="26" />' in _xml
        assert '<property name="ipandora.left_out.not_asked_for" value="25" />' in _xml
        assert 'ipandora.left_out' not in to_junit(self._report([])) and 'not_asked_for' not in to_junit(self._report([_asked]))

    def test_it_is_masked(self):
        _secret = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'  # pragma: allowlist secret
        _entry = left_out.entry('addopts = -k ' + _secret, 'pytest.ini:2', left_out.CONFIG, left_out.CASE, ['t.py::b'])
        _report = self._report([_entry])
        assert _secret not in to_json(_report) + to_html(_report) + to_junit(_report)
        _named = left_out.entry('x', 'c.py', left_out.CODE, left_out.CASE, ['t.py::test_a[{}]'.format(_secret)])
        assert _secret not in json.dumps(RunResult(run_id='r', left_out=[_entry, _named]).summary())

    def test_read_back(self):
        _report = self._report()
        assert build_from_dict(json.loads(to_json(_report))).left_out == _report.left_out == self.ENTRIES
        _run_ = RunResult(run_id='r', left_out=self.ENTRIES, scope=['tests'])
        assert RunResult.from_dict(json.loads(json.dumps(_run_.to_dict()))) == _run_
        assert RunResult.from_dict({'left_out': None, 'scope': None}) == RunResult(run_id='')

    def test_when_the_process_was_lost(self):
        _entries = [{'what': 'run', 'run_id': 'r'},
                    {'what': 'collected', 'cases': ['t.py::a', 't.py::b'], 'left_out': self.ENTRIES[:1], 'scope': ['tests']},
                    {'what': 'began', 'nodeid': 't.py::a'}]
        _result = progress.rebuild(_entries, 'gone')
        assert _result.left_out == self.ENTRIES[:1] and _result.scope == ['tests'] and not _result.narrowed


class TestMerged:

    def _shard(self, run_id, ran, *entries):
        return json.loads(to_json(build(RunResult(
            run_id=run_id, cases=[CaseResult(_n, 'passed', checks=[{'ok': True, 'claim': 'c'}]) for _n in ran],
            left_out=list(entries)))))

    def _entry(self, names, by='addopts = -k x', origin=left_out.CONFIG, kind=left_out.CASE):
        return left_out.entry(by, 'pytest.ini:2', origin, kind, names)

    def test_what_no_shard_ran(self):
        _merged = merge([self._shard('a', ['t.py::a'], self._entry(['t.py::b', 't.py::c'])),
                         self._shard('b', ['t.py::b'], self._entry(['t.py::c', 't.py::d']))])
        assert _merged.left_out == [self._entry(['t.py::c', 't.py::d'])]
        assert '另有 2 条用例没有运行' in _merged.verdict['sentence']

    @pytest.mark.parametrize('ran', ['t.py::TestA::test_b[x[1]-a::b]', 't.py::TestA::test_b'])
    def test_a_case_another_shard_ran_under_its_full_name(self, ran):
        _merged = merge([self._shard('a', ['u.py::a'], self._entry(['t.py::TestA::test_b']),
                                     self._entry(['t.py'], kind=left_out.FILE), self._entry(['v.py'], kind=left_out.FILE)),
                         self._shard('b', [ran])])
        assert _merged.left_out == [self._entry(['v.py'], kind=left_out.FILE)]

    def test_what_makes_a_shard_is_not_left_out(self):
        _merged = merge([self._shard('a', ['t.py::a'], self._entry(['t.py::b'], origin=left_out.COMMAND)),
                         self._shard('b', ['t.py::b[1]'], self._entry(['t.py::b'], by='python_functions = x'),
                                     self._entry(['t.py'], by='collect_ignore', kind=left_out.FILE))])
        assert _merged.left_out == [] and _merged.verdict['sentence'] == '2 条用例全部通过。'


def test_the_command(project):
    """The whole of it, as someone sees it: the terminal, the exit code, and what the gate does."""
    (project / 'pytest.ini').write_text('[pytest]\naddopts = -k smoke\n', encoding='utf-8')
    (project / 'tests' / 'test_a.py').write_text('def test_smoke():\n    assert 1 + 1 == 2\n\n\n'
                                                 'def test_pay():\n    assert 2 + 2 == 5\n', encoding='utf-8')

    def _command(*args):
        _env = dict(os.environ, PYTHONPATH=SRC, HOME=str(project), PYTHONIOENCODING='utf-8')
        _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'run', 'tests', '--no-archive', '--no-store',
                                '--no-report', *args], cwd=str(project), env=_env, capture_output=True, text=True,
                               encoding='utf-8', timeout=120)
        return _done.returncode, _done.stdout
    _code, _out = _command('--no-baseline')
    assert _code == 0 and '共有 3 条用例，运行了 1 条；需要看：另有 2 条用例没有运行，不是命令行上选的' in _out
    assert '    2 条用例  pytest.ini:2 addopts = -k smoke\n' in _out and '      ' + PAY in _out
    assert '所有用例都计入分母' not in _out
    _code, _out = _command('--baseline', 'base.json', '--fail-on-weakened')
    assert _code == 1 and '没有运行：pytest.ini:2  addopts = -k smoke' in _out
