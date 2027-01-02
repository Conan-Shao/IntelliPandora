# -*- coding: utf-8 -*-
"""
core/cli.py, read exactly: what a command is shown as, what a judgement of
its result says, and the corners of running one that the other tests do not
reach. Written against the mutants that survived the protocols suite
(docs/design/decisions/34 §A3).
"""
import os
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

from ipandora.core import cli, tracing
from ipandora.core.assertion.check import Source
from ipandora.core.assertion.jsonpath import MISSING
from ipandora.core.evidence import recorder
from ipandora.core.report.redact import MASK


@pytest.fixture
def case():
    recorder.begin('test_cli_mutants::case')
    yield recorder.current()
    recorder.end('test_cli_mutants::case')


class _Clock:
    """The time module, with perf_counter answered by `ticks`."""

    def __init__(self, ticks):
        self.perf_counter = ticks

    def __getattr__(self, name):
        import time
        return getattr(time, name)


class _Path(os.PathLike):
    """A path whose text is not its path, as os.DirEntry's is not."""

    def __fspath__(self):
        return '/data/in.csv'

    def __str__(self):
        return '<a path>'


class TestShown:

    def test_a_path_is_shown_as_its_path_and_anything_else_as_text(self):
        assert cli.shown_args(['cat', _Path(), 5, b'b']) == ['cat', '/data/in.csv', '5', 'b']

    def test_what_is_not_a_result_is_missing(self):
        assert cli.seen(object(), 'stdout') is MISSING
        assert cli.seen(NS(stdout=None, _masked=('x',)), 'stdout') is None


class TestJudgements:

    def test_an_exit_code_of_something_without_stderr(self):
        _c = cli.exit_is(NS(returncode=1), 0)
        assert (_c.ok, _c.expr) == (False, 'exit code = 1 (expected 0)')

    def test_stderr_of_something_without_a_mask(self):
        assert cli.exit_ok(NS(returncode=2, stderr='a\nboom\n')).expr == 'exit code = 2 (expected 0); stderr: 「a | boom」'

    @pytest.mark.parametrize('read', [cli.stdout, cli.stderr, cli.lines, cli.json_lines])
    def test_what_was_not_captured_is_still_the_commands(self, read):
        _c = read(NS(stdout=None, stderr=None)) == ['x']
        assert not _c.ok and _c.src == Source.API

    def test_a_line_that_is_not_json_is_the_commands_too(self):
        _c = cli.json_lines(NS(stdout='{"a": 1}\nnot json\n')).len() == 1
        assert not _c.ok and _c.src == Source.API and 'line 2 of stdout is not JSON' in _c.expr

    def test_a_short_option_with_one_letter(self):
        _help = NS(stdout='usage: t [-X]\n\n  -X        expand\n', stderr='', command='t --help')
        assert [_c.ok for _c in cli.offers(_help, '-X', 'X-')] == [True, False]
        assert cli.offers(_help, '-X')[0].expr == '-X is in the help of: t --help'


class TestDrain:
    """What a killed command had written, when what is still holding its pipes keeps them open."""

    def _partial(self):
        return subprocess.TimeoutExpired(['x'], 1, output=b'out', stderr=b'err')

    def test_more_written_since(self):
        class _Process:
            def communicate(self, timeout):
                raise subprocess.TimeoutExpired(['x'], timeout, output=b'out and more', stderr=None)
        assert cli._drain(_Process(), self._partial(), bytes.decode) == ('out and more', 'err')

    def test_nothing_more(self):
        class _Process:
            def communicate(self, timeout):
                raise subprocess.TimeoutExpired(['x'], timeout, output=None, stderr=b'err and more')
        assert cli._drain(_Process(), self._partial(), bytes.decode) == ('out', 'err and more')

    def test_the_pipes_already_closed(self):
        class _Process:
            def communicate(self, timeout):
                raise ValueError('I/O operation on closed file')
        assert cli._drain(_Process(), self._partial(), bytes.decode) == ('out', 'err')


class TestRunning:

    def test_an_encoding_alone_gives_text(self, case):
        _r = cli.run([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(bytes([0xe9]))'],
                     text=False, encoding='latin-1')
        assert _r.stdout == 'é'

    def test_an_encoding_alone_still_replaces_what_it_cannot_decode(self, case):
        _r = cli.run([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(bytes([0xff]))'],
                     text=False, encoding='utf-8')
        assert _r.stdout == '\ufffd'

    def test_an_error_handler_alone_gives_text(self, case):
        _r = cli.run([sys.executable, '-c', 'import sys; sys.stdout.buffer.write(bytes([0xff]))'],
                     text=False, errors='backslashreplace')
        assert _r.stdout == '\\xff'

    def test_what_a_timed_out_command_wrote_is_decoded_its_way(self, case):
        _code = 'import sys, time; sys.stdout.buffer.write(bytes([0xe9])); sys.stdout.flush(); time.sleep(30)'
        with pytest.raises(cli.CommandTimeoutError) as _raised:
            cli.run([sys.executable, '-c', _code], encoding='latin-1', timeout=2)
        assert _raised.value.result.stdout == 'é'

    def test_how_long_it_took(self, case, monkeypatch):
        # core/cli.py's own clock, not the time module's: anything else in the process reading
        # time.perf_counter meanwhile would take a tick or end them (CR83)
        _ticks = iter([100.0, 100.2345678])
        monkeypatch.setattr(cli, 'time', _Clock(lambda: next(_ticks)))
        assert cli.run([sys.executable, '-c', '']).ms == 234.6

    def test_a_traceparent_that_cannot_be_read(self, case, monkeypatch):
        monkeypatch.setattr(tracing, 'enabled', lambda: True)
        cli.run([sys.executable, '-c', ''], env=dict(os.environ, TRACEPARENT='not one'))
        assert case.exchanges[-1]['trace_id'] == ''

    def test_a_limit_as_it_is_written(self, case):
        with pytest.raises(cli.CommandTimeoutError) as _raised:
            cli.run([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=1e-06)
        assert '命令在 1e-06 秒内没有结束' in str(_raised.value)

    @pytest.mark.skipif(os.name != 'posix', reason='process groups')
    def test_interrupted_it_ends_with_what_it_started(self, case, monkeypatch):
        _killed = []
        monkeypatch.setattr(cli, '_kill', lambda process, group: _killed.append(group) or process.kill())

        def _interrupted(self, *args, **kwargs):
            raise KeyboardInterrupt
        monkeypatch.setattr(subprocess.Popen, 'communicate', _interrupted)
        with pytest.raises(KeyboardInterrupt):
            cli.run([sys.executable, '-c', 'import time; time.sleep(30)'])
        assert _killed == [True]
        assert case.exchanges[-1]['reason'] == 'interrupted'


def test_mask_is_still_the_mask():
    assert MASK in cli.shown_args(['x', '--token', 's'])


class TestTheHelp:
    """What a tool's help offers, as a contract surface: read from where help lists things, nowhere else."""

    @pytest.mark.parametrize('args, program', [
        (None, 'tool'), ([], 'tool'), ('git log --oneline', 'git'), (['/usr/bin/git', 'log'], 'git'),
        (['/usr/bin/python3', '-m', 'pip', 'install'], 'pip'),
        (['PYTHON3.12', '-X', 'dev', '-m', 'json.tool', '--help'], 'json.tool'),
        (['python3', '-m'], 'python3'), (['python3', '-m', 'venv'], 'venv'), (['', 'x'], 'tool'),
        (['/opt/bin/'], 'tool'), ([_Path()], 'in.csv'), ([b'/usr/bin/git', b'log'], 'git'), (b'git log', 'git'),
    ])
    def test_the_program(self, args, program):
        assert cli.program_of(NS(args=args)) == program

    def test_the_program_of_what_is_not_a_result(self):
        assert cli.program_of(object()) == 'tool'

    def test_the_lines_that_list_options(self):
        _help = ('Usage: t [--a]\n'
                 '       [--b]\n'
                 'continued no more\n'
                 '\n'
                 'Options:\n'
                 '  --c   c\n'
                 'prose mentions --d\n'
                 '  -e, --f  f\n'
                 '  usage: again [--g]\n'
                 '\tmore [--h]\n')
        assert cli._option_lines(_help) == ['Usage: t [--a]', '       [--b]', '  --c   c', '  -e, --f  f',
                                            '  usage: again [--g]', '\tmore [--h]']
        assert cli._option_lines('  see --docs\nusage: t\n') == ['usage: t']        # prose before the usage

    def test_the_surface(self):
        _help = ('usage: shop [-h] [--json] [--[no-]color] {list,show} ...\n'
                 '\n'
                 'positional arguments:\n'
                 '  {list,show}\n'
                 '\n'
                 'a sentence about --hash, which is not an option of shop\n'
                 '\n'
                 'Available Commands:\n'
                 '  pay, p       Pay an order\n'
                 '  refund\n'
                 'Not a command line\n'
                 '  ignored      after the list ended\n'
                 '\n'
                 'Commands:\n'
                 '  cancel   Cancel\n'
                 '\n'
                 '  later    not under a heading\n')
        _s = cli.surface(NS(args=['shop', '--help'], stdout=_help, stderr='  --verbose  more\n'))
        assert (_s.kind, _s.name, _s.notes) == ('cli', 'shop', [])
        assert sorted(_s.items) == ['command cancel', 'command list', 'command p', 'command pay', 'command refund',
                                    'command show', 'option --color', 'option --json', 'option --no-color',
                                    'option --verbose']
        assert all(_v == {} for _v in _s.items.values())

    def test_a_surface_named_and_one_with_nothing_readable(self):
        _s = cli.surface(NS(args=['x'], stdout='just prose\n', stderr=None), name='mine')
        assert (_s.name, _s.items, _s.notes) == ('mine', {}, [
            'the help offers no long option and no subcommand this can read'])
