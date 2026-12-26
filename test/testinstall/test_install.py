# -*- coding: utf-8 -*-
"""
@File  : test_install.py
@Time  : 2026-12-26

What a user gets from `pip install intellipandora` (decision 35 §A1): the
quickstart from the wheel with the core dependencies only, what needs an extra
says which one, and each extra alone is enough for what it is for. See
conftest.py for how the environments are made.
"""
import json
import os

import pytest

# the modules each extra is for; `test` is this repository's own
EXTRAS = {
    'ai': ('ipandora.ai', 'anthropic'),
    'parallel': ('xdist', 'pytest_timeout'),
    'web': ('ipandora.core.web', 'ipandora.core.a11y', 'ipandora.core.perf', 'pytest_playwright'),
    'visual': ('ipandora.core.assertion.visual', 'PIL', 'pixelmatch'),
    'mcp': ('ipandora.core.mcp.server', 'ipandora.core.mcptest', 'ipandora.core.eval.mcp_world'),
    'inspect': ('ipandora.core.eval.inspect_log', 'inspect_ai'),
    'stats': ('ipandora.core.eval.batch',),
    'android': ('ipandora.core.android', 'uiautomator2', 'selenium'),
    'ios': ('ipandora.core.ios', 'appium'),
    'grpc': ('ipandora.core.rpc',),
    'kafka': ('ipandora.core.kafka',),
}

# the modules that cannot be imported without an extra, and which one
NEEDS = {
    'ipandora.core.mcp.server': 'mcp',
    'ipandora.core.mcptest': 'mcp',
    'ipandora.core.eval.mcp_world': 'mcp',
    'ipandora.core.eval.batch': 'stats',
    'ipandora.core.rpc': 'grpc',
    'ipandora.core.kafka': 'kafka',
}

IMPORT_ALL = '''
import importlib, json, pkgutil, ipandora
_bad = {}
for _m in pkgutil.walk_packages(ipandora.__path__, 'ipandora.'):
    if '.templates' in _m.name or _m.name.endswith('.__main__'):
        continue
    try:
        importlib.import_module(_m.name)
    except ImportError as exc:
        _bad[_m.name] = str(exc)
print(json.dumps(_bad))
'''


def said(result):
    return 'exit {}\n{}\n{}'.format(result.returncode, result.stdout[-2000:], result.stderr[-2000:])


class TestTheCoreAlone:

    def test_the_version_is_the_wheels(self, core, wheel, tmp_path):
        _r = core.ipandora('-V', cwd=tmp_path)
        assert _r.returncode == 0 and _r.stdout.strip() == wheel.version, said(_r)

    @pytest.mark.parametrize('layout', ['minimal', 'full'])
    def test_the_quickstart(self, core, tmp_path, layout):
        """docs/guide/quickstart.md, step by step; then the gate catches a case that judges less."""
        _r = core.ipandora('init', 'my-tests', '--layout', layout, cwd=tmp_path)
        assert _r.returncode == 0, said(_r)
        _project = tmp_path / 'my-tests'

        _r = core.ipandora('run', 'tests', '--report-dir', 'out', cwd=_project)
        assert _r.returncode == 0 and '通过率 100.0%' in _r.stdout, said(_r)
        assert list(_project.glob('out/**/report.html')), said(_r)

        _r = core.ipandora('run', 'tests', '--update-baseline', cwd=_project)
        assert _r.returncode == 0, said(_r)
        assert json.loads((_project / 'conf' / 'judgements.json').read_text(encoding='utf-8'))['cases']

        _r = core.ipandora('run', 'tests', '--fail-on-weakened', cwd=_project)
        assert _r.returncode == 0, said(_r)
        if layout == 'full':
            _r = core.ipandora('check', 'layout', cwd=_project)
            assert _r.returncode == 0, said(_r)

        for _test in _project.glob('tests/**/test_*.py'):
            _test.write_text('def test_nothing():\n    pass\n', encoding='utf-8')
        _r = core.ipandora('run', 'tests', '--fail-on-weakened', cwd=_project)
        assert _r.returncode == 1, said(_r)

    def test_what_cannot_be_imported_is_what_needs_an_extra(self, core, tmp_path):
        """A core module that starts to need an optional package appears here."""
        _r = core.run_python(IMPORT_ALL, tmp_path)
        assert _r.returncode == 0, said(_r)
        assert set(json.loads(_r.stdout.splitlines()[-1])) == set(NEEDS), said(_r)

    @pytest.mark.parametrize('module', ['ipandora.core.mcptest', 'ipandora.core.rpc', 'ipandora.core.kafka'])
    def test_a_module_of_an_extra_says_which(self, core, tmp_path, module):
        _r = core.run_python('import ' + module, tmp_path)
        assert _r.returncode == 1 and 'pip install intellipandora[{}]'.format(NEEDS[module]) in _r.stderr, said(_r)

    @pytest.mark.parametrize('args, extra', [
        (['mcp'], 'mcp'),
        (['run', '.', '--workers', '2'], 'parallel'),
        (['run', '.', '--timeout', '5'], 'parallel'),
    ], ids=lambda _v: ' '.join(_v) if isinstance(_v, list) else _v)
    def test_a_command_that_needs_an_extra(self, core, tmp_path, args, extra):
        _r = core.ipandora(*args, cwd=tmp_path)
        assert _r.returncode == 2, said(_r)
        assert 'pip install intellipandora[{}]'.format(extra) in _r.stderr, said(_r)
        assert _r.stdout == '', said(_r)                # `mcp` speaks its protocol there


class TestEachExtraAlone:

    def test_every_extra_is_here(self, wheel):
        assert set(EXTRAS) == set(wheel.extras) - {'test'}

    @pytest.mark.parametrize('extra', sorted(EXTRAS))
    def test_it_is_enough(self, wheel, tmp_path, extra):
        if extra == 'ai' and not os.path.isdir(os.path.join(os.path.dirname(__file__), '..', '..', 'src',
                                                            'ipandora', 'ai')):
            pytest.skip('ai/ is not in this tree')
        _env = wheel.install(tmp_path / 'env', extra)
        _r = _env.run_python('import ' + ', '.join(EXTRAS[extra]), tmp_path)
        assert _r.returncode == 0, said(_r)
