# -*- coding: utf-8 -*-
"""
@File  : test_exit_codes.py
@Time  : 2026-12-26

The exit code is what a script and CI read (decision 35 §A1): a command that
could not do what was asked never exits 0, and says why in a line rather than
a traceback. One row per wrong use; a new sub-command or option that takes a
file gets its rows here.
"""
import json
import os
import subprocess
import sys

import pytest

from ipandora.run.commandmanager import CommandManager

PASSING = 'from ipandora.core.assertion import passed, require\n\n\ndef test_a():\n    require(passed("x", "5 = 5"))\n'
FAILING = 'def test_red():\n    assert 1 == 2\n'


def ipandora(*args, cwd, before=''):
    """The command in a process of its own, with `before` run first in it."""
    _env = {_k: _v for _k, _v in os.environ.items() if not _k.startswith('IPANDORA_')}
    _env['HOME'] = str(cwd)
    return subprocess.run(
        [sys.executable, '-c', 'import sys; {}; from ipandora.run import command_line; '
                               'sys.argv = ["ipandora"] + sys.argv[1:]; command_line()'.format(before or 'pass')]
        + list(args), cwd=str(cwd), env=_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)


@pytest.fixture(scope='module')
def made(tmp_path_factory):
    """A report.json to give the commands that read one."""
    _dir = tmp_path_factory.mktemp('made')
    (_dir / 'cases').mkdir()
    (_dir / 'cases' / 'test_a.py').write_text(PASSING, encoding='utf-8')
    _r = ipandora('run', 'cases', '--report-dir', 'rep', '--no-archive', cwd=_dir)
    assert _r.returncode == 0, _r.stdout + _r.stderr
    return str(_dir / 'rep' / 'report.json')


@pytest.fixture
def place(tmp_path):
    """`cases/` passes; `afile` is a file where a directory is wanted, `adir` the other way round."""
    (tmp_path / 'cases').mkdir()
    (tmp_path / 'cases' / 'test_a.py').write_text(PASSING, encoding='utf-8')
    (tmp_path / 'adir').mkdir()
    for _name, _text in (('afile', 'x'), ('bad.json', '{bad'), ('list.json', '[]'), ('bad.yaml', 'a: [1')):
        (tmp_path / _name).write_text(_text, encoding='utf-8')
    return tmp_path


WRONG = '''
|
nosuch | invalid choice

init afile | Not a directory
init afile/x | Not a directory
skill afile | Not a directory

check |
check layout adir | nothing to check
check layout nope | nothing to check

run cases --baseline nope.json | --baseline nope.json: no such file
run cases --baseline adir | --baseline adir: no such file
run cases --baseline nope.json --fail-on-weakened | --baseline nope.json: no such file
run cases --baseline bad.json --update-baseline | cannot update the baseline bad.json
run cases --baseline list.json --update-baseline | cannot update the baseline list.json
run cases --baseline afile/b.json --update-baseline | afile
run cases --compare-with nope.json | nope.json
run cases --compare-with bad.json | bad.json
run cases --report-dir afile/x | afile
run cases --junit-xml afile/x.xml | afile
run cases --workers many | workers must be
run cases --timeout -1 | timeout must be positive

merge REPORT -o afile | afile
merge nope.json -o o | nope.json
merge bad.json -o o | bad.json
merge list.json -o o | list.json
merge REPORT -o o --baseline nope.json | nope.json
merge REPORT -o o --baseline bad.json | bad.json
merge REPORT -o o --junit-xml afile/x.xml | afile
merge REPORT -o o --compare-with bad.json | bad.json

eval |
eval run nope.py | no such spec file
eval run bad.yaml | a spec is a Python file
eval selfcheck nope.py | no such spec file
eval inspect nope | nope
eval code adir | nothing to grade
eval code adir --base HEAD |
eval f2p adir | --fix
eval f2p-selfcheck adir --task nope | nope
eval records bad.json |
eval records list.json | not an IntelliPandora evaluation run
eval compare REPORT |
eval compare bad.json bad.json |
eval noise nope | nope
eval plan list.json | not an IntelliPandora evaluation run
eval table bad.json | bad.json:1
eval table list.json | list.json:1
eval figures nope -o o | nope
eval to-inspect bad.yaml |
eval samples bad.json -o o |
eval agreement bad.json | bad.json:1
eval agreement list.json | list.json:1

mcp --transport nosuch | invalid choice
'''
ROWS = [tuple(_p.strip() for _p in _line.split('|')) for _line in WRONG.strip().splitlines() if _line]


@pytest.mark.parametrize('line, said', ROWS, ids=[_r[0] or 'nothing' for _r in ROWS])
def test_a_wrong_use_exits_2_and_says_why(place, made, line, said):
    _r = ipandora(*[made if _a == 'REPORT' else _a for _a in line.split()], cwd=place)
    _all = _r.stdout + _r.stderr
    assert _r.returncode == 2 and 'Traceback' not in _all, _all
    assert said in _r.stderr, _all


@pytest.mark.parametrize('text, said', [('web: [1', 'is not YAML'), ('- a', 'top level must be a mapping')])
@pytest.mark.parametrize('line', ['run cases', 'merge REPORT -o o', 'check layout cases', 'eval records REPORT', 'mcp'])
def test_a_config_that_cannot_be_read(place, made, line, text, said):
    """Every command that needs the framework reads it; it was a traceback of twenty frames (CR86)."""
    (place / 'conf').mkdir()
    (place / 'conf' / 'config.yaml').write_text(text, encoding='utf-8')
    _r = ipandora(*[made if _a == 'REPORT' else _a for _a in line.split()], cwd=place)
    assert _r.returncode == 2 and 'Traceback' not in _r.stderr, _r.stdout + _r.stderr
    assert 'config.yaml' in _r.stderr and said in _r.stderr, _r.stderr


def test_every_command_has_its_rows():
    CommandManager()
    CommandManager()                # a second one in the process: the options were on the class, and clashed
    from ipandora.run.cmd import Cmd
    assert {_line.split()[0] for _line, _ in ROWS if _line} - {'nosuch'} == set(Cmd.cmd_map)


class TestTheVerdictIsOne:
    """What ran and did not pass is 1, not 2: see the table in docs/guide/ci.md."""

    @pytest.mark.parametrize('body', [FAILING, 'def broken(:\n', ''], ids=['red', 'not python', 'no case'])
    def test_run(self, place, body):
        (place / 'cases' / 'test_a.py').write_text(body, encoding='utf-8')
        assert ipandora('run', 'cases', cwd=place).returncode == 1

    def test_a_baseline_with_conflict_markers_does_not_open_the_gate(self, place):
        assert ipandora('run', 'cases', '--update-baseline', cwd=place).returncode == 0
        _baseline = place / 'conf' / 'judgements.json'
        assert ipandora('run', 'cases', '--fail-on-weakened', cwd=place).returncode == 0
        _baseline.write_text('<<<<<<< HEAD\n' + _baseline.read_text(encoding='utf-8'), encoding='utf-8')
        assert ipandora('run', 'cases', '--fail-on-weakened', cwd=place).returncode == 1

    def test_grading_against_a_baseline_that_is_not_there(self, place):
        """It read `PASS ... not weaker than the baseline`, with nothing compared (CR86)."""
        _r = ipandora('eval', 'code', '.', '--tests', 'cases', '--baseline', 'nope.json', cwd=place)
        assert _r.returncode == 1 and '基线 nope.json 不存在' in _r.stdout, _r.stdout + _r.stderr

    def test_an_outdated_skill(self, place):
        assert ipandora('skill', '--check', 'adir', cwd=place).returncode == 1


class TestAWarningIsNotTheEnd:

    # as when ai/ is deleted, which is supported: docs/design/decisions/03
    WITHOUT_AI = "sys.modules['ipandora.ai'] = None"

    @pytest.mark.parametrize('body, code', [(FAILING, 1), (PASSING, 0)], ids=['red', 'green'])
    def test_ai_enabled_without_ai_still_runs_the_suite(self, place, body, code):
        """It printed the warning, then the help, and exited 0 with nothing run."""
        (place / 'conf').mkdir()
        (place / 'conf' / 'config.yaml').write_text('ai:\n  enabled: true\n', encoding='utf-8')
        (place / 'cases' / 'test_a.py').write_text(body, encoding='utf-8')
        _r = ipandora('run', 'cases', '--report-dir', 'rep', '--no-archive', cwd=place, before=self.WITHOUT_AI)
        assert _r.returncode == code, _r.stdout + _r.stderr
        assert 'the AI extra is missing' in _r.stderr
        _report = json.loads((place / 'rep' / 'report.json').read_text(encoding='utf-8'))
        assert len(_report['cases']) == 1

    def test_it_is_on_stderr(self, capsys):
        """`ipandora mcp` warns before it serves, and speaks its protocol on stdout."""
        CommandManager.warn('watch out')
        _out = capsys.readouterr()
        assert _out.out == '' and 'watch out' in _out.err


class TestAnErrorNobodyExpected:

    def test_v_shows_the_traceback(self, place):
        _r = ipandora('-v', 'init', 'afile', cwd=place)
        assert _r.returncode == 1 and 'Traceback' in _r.stderr and 'NotADirectoryError' in _r.stderr

    def test_an_oserror_that_names_no_file_keeps_its_traceback(self, place):
        _r = ipandora('init', 'new', cwd=place, before='import os; os.makedirs = '
                                                      'lambda *a, **k: (_ for _ in ()).throw(ConnectionError("gone"))')
        assert _r.returncode == 1 and 'Traceback' in _r.stderr and 'gone' in _r.stderr
