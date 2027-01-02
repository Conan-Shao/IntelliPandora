# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : cli.py
@Time  : 2026-12-03

A command-line tool as the system under test (docs/design/decisions/22): a
test runs the command with `cli.run()`, which is `subprocess.run()` with the
few things a test needs added, and judges what came back with the same
judgements as an HTTP response.

    from ipandora.core import cli
    from ipandora.core.assertion import assert_all, field

    def test_list_orders():
        r = cli.run(['shop', 'orders', 'list', '--json'])
        assert_all(
            cli.exit_ok(r),
            field(r, 'orders').len() > 0,           # stdout, read as JSON
            cli.stderr(r) == '',
        )

What `run()` adds, and nothing else:

1. **Evidence**: every command -- the command line, the exit code, stdin,
   stdout, stderr, the time it took, where it ran -- in the case's evidence,
   next to its HTTP requests. Values of options named like credentials
   (`--token X`, `--password=X`) and the values listed in `mask=` are
   replaced before anything is recorded; the environment is recorded by the
   names of the variables the test set, never their values.
2. **A command that cannot hang the run**: a time limit by default, and at
   the limit the command and everything it started are killed; stdin is
   closed unless the test gives input, so a tool that asks a question gets
   end-of-file instead of waiting.
3. **Attribution**: a command that did not start (CommandNotFoundError,
   CommandNotExecutableError) or did not finish in time (CommandTimeoutError)
   says nothing about what the tool answers; triage tells those from an exit
   code or an output the test did not expect. Still the exceptions
   subprocess raises -- FileNotFoundError, PermissionError, TimeoutExpired,
   CalledProcessError -- by type, so `except` clauses work as before.
4. **Tracing**: with `tracing.enabled`, a TRACEPARENT variable in the
   command's environment, one trace per case (core/tracing.py).

Nothing to install: the standard library only.
"""
import json
import os
import re
import shlex
import signal
# bandit B404: running the command under test is this module's purpose; never through a shell unless the test asks
import subprocess  # nosec B404
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

from ipandora.core.assertion import made
from ipandora.core.assertion.check import Check, Source
from ipandora.core.assertion.field import Field, that
from ipandora.core.assertion.jsonpath import MISSING
from ipandora.core.report.redact import MASK, SECRET_KEYS, redact_text
from ipandora.utils.quoted import said

DEFAULT_TIMEOUT = 60.0
"""Seconds a command may run when the test gives no `timeout=`. `timeout=None` is no limit."""

KILL_GRACE = 5.0
"""Seconds to wait for a killed command's output before going on with what was read."""

PROTOCOL = 'cli'
TRACEPARENT = 'TRACEPARENT'
"""The variable a child process reads its trace context from (OpenTelemetry's environment carrier)."""

KILLED = -9
"""The exit code given to a command killed at its time limit that the system has not yet reported on."""

STDERR_SHOWN = 300
"""Characters of stderr quoted in a failed judgement or an error message; the evidence has all of it."""


class CommandNotFoundError(FileNotFoundError):
    """The executable is not there: not on PATH, or a path that does not exist."""

    def __init__(self, message: str, original: OSError):
        super().__init__(original.errno, original.strerror, original.filename)
        self.message = message

    def __str__(self):
        return self.message


class CommandNotExecutableError(PermissionError):
    """The file is there and may not be executed."""

    def __init__(self, message: str, original: OSError):
        super().__init__(original.errno, original.strerror, original.filename)
        self.message = message

    def __str__(self):
        return self.message


class CommandTimeoutError(subprocess.TimeoutExpired):
    """
    The command did not end within the time limit and was killed. `output`
    and `stderr` are what it had written by then; `result` is the same as a
    Result (returncode: how the kill ended it).
    """

    def __init__(self, message: str, result: 'Result', timeout: float):
        super().__init__(result.args, timeout, output=result.stdout, stderr=result.stderr)
        self.message, self.result = message, result

    def __str__(self):
        return self.message


class CommandFailedError(subprocess.CalledProcessError):
    """`check=True` and the command ended with a non-zero exit code. `result` is the Result."""

    def __init__(self, message: str, result: 'Result'):
        super().__init__(result.returncode, result.args, output=result.stdout, stderr=result.stderr)
        self.message, self.result = message, result

    def __str__(self):
        return self.message


class Result(subprocess.CompletedProcess):
    """
    What a command did: `args`, `returncode`, `stdout`, `stderr` as
    subprocess gives them, and

    - `ms`: how long it ran;
    - `command`: the command line as the report shows it, credentials replaced;
    - `text`: stdout as the judgements read it, so `field(result, 'a.b')` and
      `schema_conforms(result, schema)` read stdout as JSON the way they read
      an HTTP body.

    `stdout`, `stderr` and `args` are what the command wrote and was given,
    for the test's own code. What a judgement reads -- `text`, and through
    `cli.stdout()`, `cli.stderr()`, `cli.lines()`, `cli.json_lines()` -- has
    the values of `mask=` replaced, as the evidence has: a judgement quotes
    what it compared, and that goes into the report.
    """

    def __init__(self, args, returncode, stdout=None, stderr=None, ms: float = 0.0,
                 command: str = '', shown: Optional[List[str]] = None, masked: Sequence[str] = ()):
        super().__init__(args, returncode, stdout, stderr)
        self.ms, self.command = ms, command
        self.shown = list(shown or [])
        self._masked = tuple(masked)

    @property
    def text(self):
        return seen(self, 'stdout')

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def __repr__(self):
        # pytest quotes this in a failed `assert r.ok`: the command as shown, never the arguments as given
        return 'Result({}: {})'.format(self.command or 'command', outcome(self.returncode))

    def json(self) -> Any:
        """stdout parsed as JSON; raises ValueError when it is not. In a judgement use field(), which does not raise."""
        return json.loads(_text(self.stdout))

    def as_tool(self, name: Optional[str] = None) -> Dict[str, Any]:
        """
        This command as a tool-call record of the trajectory format
        (core/eval/trajectory.py), for a harness that runs commands on an
        agent's behalf: the name is the program's unless given, the error is
        the exit code and stderr of a command that failed. Credentials are
        replaced as in the evidence.
        """
        from ipandora.core.eval import trajectory
        _name = name or (os.path.basename(self.shown[0]) if self.shown else 'command')
        _error = '' if self.returncode == 0 else '{}{}'.format(
            outcome(self.returncode), _stderr_hint(self.stderr, self._masked))
        return trajectory.tool(_name, {'argv': list(self.shown)}, result=_text(seen(self, 'stdout')), error=_error)


# --------------------------------------------------------------------------
# what is shown: the command line and the output, credentials replaced
# --------------------------------------------------------------------------

def _text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode('utf-8', errors='replace')
    return str(value)


def _masked_text(text: str, mask: Iterable[str]) -> str:
    """
    `text` with every value of `mask` replaced, in one pass: replaced one
    value after another, a later value (`D`) was found again inside the mask
    an earlier one had left (CR35). Longest first, so a value that contains
    another goes whole.
    """
    _values = sorted({_s for _s in mask if _s}, key=lambda _s: (-len(_s), _s))
    if not _values or not text:
        return text
    return re.sub('|'.join(re.escape(_s) for _s in _values), lambda _m: MASK, text)


def seen(result: Any, which: str) -> Any:
    """
    `result.stdout` or `result.stderr` as a judgement reads it: with the
    values of `mask=` replaced when there are any in it, as it was written
    otherwise (bytes stay bytes). MISSING for what is not a command's result.
    """
    _value = getattr(result, which, MISSING)
    _mask = getattr(result, '_masked', ())
    if _value is MISSING or _value is None or not _mask:
        return _value
    _shown = _masked_text(_text(_value), _mask)
    return _value if _shown == _text(_value) else _shown


def _secrets(mask) -> List[str]:
    """`mask=` as a list of non-empty strings: one value alone, or several."""
    if mask is None:
        return []
    _values = [mask] if isinstance(mask, (str, bytes)) else list(mask)
    return sorted({_text(_v) for _v in _values if _v})


def shown_args(args: Any, mask: Iterable[str] = ()) -> List[str]:
    """
    The arguments as the evidence shows them. Replaced:

    - the value after an option named like a credential: `--token X`, `-password X`;
    - what redaction replaces in any text: `--api-key=X`, `Authorization: Bearer X`, a JWT;
    - every value in `mask`, wherever it appears.

    An option's name is all there is to go by, so `--token-file path` hides
    the path too, and `--token -v` the `-v`: too much is hidden rather than
    too little. Only a word that is plainly another long option (`--verbose`)
    is taken to mean the option before it had no value. A credential given
    positionally, or after a short option (`-p X`), has no name to know it
    by: list it in `mask=`.
    """
    _args = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
    _out: List[str] = []
    _hide = False
    for _i, _arg in enumerate(_args):
        _word = _text(os.fspath(_arg) if isinstance(_arg, os.PathLike) else _arg)
        # hidden unless it is plainly another long option: a password may start with a dash (CR35)
        if _hide and not _LONG_OPTION.match(_word):
            _out.append(MASK)
            _hide = False
            continue
        _hide = bool(_i and _word.startswith('-') and '=' not in _word and SECRET_KEYS.search(_word))
        _out.append(_masked_text(redact_text(_word), mask))
    return _out


_LONG_OPTION = re.compile(r'--[A-Za-z][\w-]*(=.*)?$', re.S)


def shown_command(args: Any, mask: Iterable[str] = (), one_string: bool = False) -> str:
    """The command line as one string: a shell command as written, an argument list quoted for a shell."""
    if one_string and isinstance(args, (str, bytes)):
        return _masked_text(redact_text(_text(args)), mask)
    return ' '.join(_quoted(_w) for _w in shown_args(args, mask))


_PLACE = '__ipandora_replaced__'


def _quoted(word: str) -> str:
    """Quoted for a shell where it has to be. The mask's own asterisks are not a reason to quote."""
    return shlex.quote(word.replace(MASK, _PLACE)).replace(_PLACE, MASK)


def outcome(returncode: int) -> str:
    """'exit 0', 'exit 2', or 'signal SIGSEGV' for a command a signal ended."""
    if returncode < 0:
        try:
            return 'signal {}'.format(signal.Signals(-returncode).name)
        except ValueError:
            return 'signal {}'.format(-returncode)
    return 'exit {}'.format(returncode)


def _stderr_hint(stderr: Any, mask: Iterable[str] = ()) -> str:
    """The end of stderr on one line -- where a tool says why it failed -- or ''."""
    _lines = [_l.strip() for _l in _masked_text(redact_text(_text(stderr)), mask).splitlines() if _l.strip()]
    if not _lines:
        return ''
    _tail = ' | '.join(_lines[-3:])
    # quoted: "ConnectionError: refused" in there is the tool's account, and triage took it for the run's own (CR101)
    return '; stderr: {}'.format(said(_tail if len(_tail) <= STDERR_SHOWN else '…' + _tail[-STDERR_SHOWN:], STDERR_SHOWN + 1))


# --------------------------------------------------------------------------
# running
# --------------------------------------------------------------------------

def _environment(env: Optional[Dict[str, str]]) -> str:
    """Which variables the test set or changed, and how many it took away: names only."""
    if env is None:
        return ''
    _set = sorted(str(_k) for _k, _v in env.items() if os.environ.get(str(_k)) != _v)
    _gone = sum(1 for _k in os.environ if _k not in env)
    _parts = ([', '.join(_set)] if _set else []) + (['去掉 {} 个'.format(_gone)] if _gone else [])
    return '；'.join(_parts)


def _kill(process: subprocess.Popen, group: bool) -> None:
    """End the command, and with `group` everything it started: they hold its pipes open otherwise."""
    if group:
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except (OSError, AttributeError):       # the group is gone, or there are no groups here
            pass
    try:
        process.kill()
    except OSError:
        pass


def _drain(process: subprocess.Popen, partial: subprocess.TimeoutExpired, decode) -> tuple:
    """What a killed command had written. Its grandchildren may still hold the pipes: wait KILL_GRACE, no longer."""
    try:
        return process.communicate(timeout=KILL_GRACE)
    except subprocess.TimeoutExpired as _still:
        return decode(_still.output if _still.output is not None else partial.output), \
            decode(_still.stderr if _still.stderr is not None else partial.stderr)
    except (OSError, ValueError):
        return decode(partial.output), decode(partial.stderr)


def run(args, *, input=None, timeout: Optional[float] = DEFAULT_TIMEOUT, check: bool = False,  # noqa: A002
        env: Optional[Dict[str, str]] = None, cwd=None, mask=(), **kwargs) -> Result:
    """
    Run a command and wait for it: `subprocess.run()`, with these differences.

    - stdout and stderr are captured, as text: UTF-8, undecodable bytes
      replaced. `text=False` gives bytes; `encoding=` another encoding.
    - `timeout` is DEFAULT_TIMEOUT seconds unless given. At the limit the
      command is killed -- with the processes it started, on POSIX, where it
      runs in a session of its own -- and CommandTimeoutError is raised.
    - Without `input`, stdin is closed (`stdin=` to give a file).
    - `mask`: values to replace wherever they appear in the evidence -- a
      password given positionally, a token the tool prints.
    - The command is recorded in the case's evidence, whatever happens.

    `check=True` raises CommandFailedError on a non-zero exit code. A test
    that judges the exit code leaves it off and uses `exit_ok()` / `exit_is()`.
    Everything else (`shell`, `stdin`, `stdout`, `stderr`, ...) goes to
    subprocess.Popen as it is.
    """
    if not isinstance(args, (str, bytes, os.PathLike)):
        args = list(args)                   # read once: an iterator shown first would reach Popen empty (CR35)
    _mask = _secrets(mask)
    _shell = bool(kwargs.get('shell'))
    _shown = shown_args(args, _mask) if not (_shell and isinstance(args, (str, bytes))) else []
    _command = shown_command(args, _mask, one_string=_shell)

    if kwargs.pop('capture_output', True):
        kwargs.setdefault('stdout', subprocess.PIPE)
        kwargs.setdefault('stderr', subprocess.PIPE)
    _as_text = kwargs.pop('text', None)
    if _as_text is None:
        _as_text = kwargs.pop('universal_newlines', None)
    if _as_text is None:
        _as_text = True
    if _as_text or kwargs.get('encoding') or kwargs.get('errors'):
        kwargs.setdefault('encoding', 'utf-8')
        kwargs.setdefault('errors', 'replace')
    if input is None:
        kwargs.setdefault('stdin', subprocess.DEVNULL)
    else:
        kwargs['stdin'] = subprocess.PIPE
    _group = os.name == 'posix' and kwargs.setdefault('start_new_session', True) is True

    def _decode(raw):
        if raw is None or isinstance(raw, str) or not kwargs.get('encoding'):
            return raw
        return bytes(raw).decode(kwargs['encoding'], errors=kwargs.get('errors') or 'strict')

    _env, _trace = env, ''
    from ipandora.core import tracing
    if tracing.enabled():
        _env = dict(os.environ if env is None else env)
        _env.setdefault(TRACEPARENT, tracing.traceparent())
        _trace = (tracing.parse(_env[TRACEPARENT]) or {}).get('trace_id', '')

    _where = {'cwd': os.fspath(cwd) if cwd is not None else os.getcwd()}
    if _environment(env):
        _where['env'] = _environment(env)
    if timeout is not None:
        _where['timeout'] = '{:g}s'.format(timeout)
    _entry = _begin(_command, _where, _masked_text(_text(input), _mask) if input is not None else None, _trace)
    _started = time.perf_counter()

    def _elapsed() -> float:
        return round((time.perf_counter() - _started) * 1000.0, 1)

    def _during() -> str:
        from ipandora.core import faults
        return faults.during()

    try:
        # bandit B603: the command is the test's own, given as a list; a shell only when the test passes shell=True
        _process = subprocess.Popen(args, env=_env, cwd=cwd, **kwargs)  # nosec B603
    except Exception as exc:
        # OSError: the system would not start it. Anything else -- a value in env that is
        # not a string -- is the call's own mistake: recorded as not started all the same (CR35)
        _program = _shown[0] if _shown else _command
        _missing_cwd = cwd is not None and not os.path.isdir(cwd)
        if isinstance(exc, FileNotFoundError) and not _missing_cwd:
            _error: Exception = CommandNotFoundError(
                '命令没有启动：找不到可执行文件 {!r}（不在 PATH 里，或路径不对）{}'.format(_program, _during()), exc)
        elif isinstance(exc, PermissionError) and not _missing_cwd:
            _error = CommandNotExecutableError(
                '命令没有启动：{!r} 不能执行（没有执行权限，或不是可执行文件）{}'.format(_program, _during()), exc)
        else:
            _error = exc
        _end(_entry, reason='not started', ms=_elapsed(),
             error=str(_error) if _error is not exc or isinstance(exc, OSError) else '{}: {}'.format(
                 type(exc).__name__, exc))
        if _error is exc:
            raise
        raise _error from exc

    try:
        try:
            _out, _err = _process.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill(_process, _group)
            _out, _err = _drain(_process, exc, _decode)
            _code = _process.poll()
            _result = Result(args, KILLED if _code is None else _code, _out, _err, _elapsed(), _command, _shown, _mask)
            _message = '命令在 {:g} 秒内没有结束，已终止：{}{}{}'.format(
                timeout, _command, _stderr_hint(_err, _mask), _during())
            _end(_entry, reason='timeout', status=_result.returncode, ms=_result.ms, error=_message,
                 response_body=_masked_text(_text(_out), _mask), stderr=_masked_text(_text(_err), _mask))
            raise CommandTimeoutError(_message, _result, timeout) from exc
    except BaseException as exc:
        if not isinstance(exc, CommandTimeoutError):
            # interrupted, or the pipes failed: no command of the case outlives it
            _kill(_process, _group)
            _end(_entry, reason='interrupted', ms=_elapsed(), error='{}: {}'.format(type(exc).__name__, exc))
        raise
    finally:
        for _pipe in (_process.stdin, _process.stdout, _process.stderr):
            try:
                if _pipe is not None:
                    _pipe.close()
            except OSError:
                pass
        if _process.poll() is None:
            try:
                _process.wait(timeout=KILL_GRACE)
            except subprocess.TimeoutExpired:
                pass

    _result = Result(args, _process.returncode, _out, _err, _elapsed(), _command, _shown, _mask)
    _end(_entry, reason=outcome(_result.returncode), status=_result.returncode, ms=_result.ms,
         response_body=_masked_text(_text(_out), _mask), stderr=_masked_text(_text(_err), _mask))
    if check and _result.returncode != 0:
        raise CommandFailedError('命令以 {} 结束：{}{}'.format(
            outcome(_result.returncode), _command, _stderr_hint(_err, _mask)), _result)
    return _result


def _begin(command: str, where: Dict[str, str], stdin: Optional[str], trace: str):
    from ipandora.core.evidence import Exchange, recorder
    return recorder.add_exchange(Exchange(
        method='CLI', url=command, protocol=PROTOCOL, request_headers=dict(where),
        request_body=stdin, trace_id=trace))


def _end(entry, **fields) -> None:
    from ipandora.core.evidence import recorder
    recorder.update_exchange(entry, **fields)


# --------------------------------------------------------------------------
# judgements
# --------------------------------------------------------------------------

def exit_is(result: Any, expected: int, name: str = None) -> Check:
    """The exit code is exactly `expected`. A failed judgement quotes the end of stderr."""
    _code = getattr(result, 'returncode', None)
    _ok = isinstance(_code, int) and not isinstance(_code, bool) and _code == expected
    if _code is None:
        _expr = 'no exit code: not the result of a command ({})'.format(type(result).__name__)
    elif not isinstance(_code, int) or isinstance(_code, bool):
        _expr = 'exit code = {!r}, not a number (expected {})'.format(_code, expected)
    else:
        _expr = 'exit code = {} (expected {})'.format(_code if _code >= 0 else outcome(_code), expected)
        if not _ok:
            _expr += _stderr_hint(getattr(result, 'stderr', None), getattr(result, '_masked', ()))
    return Check(name=name or '退出码为 {}'.format(expected), ok=_ok, expr=_expr,
                 src=Source.API, claim='exit code == {}'.format(expected))


def exit_ok(result: Any, name: str = None) -> Check:
    """
    The command succeeded: exit code 0.

    Include this in every test of a command, unless the test expects another
    code. Nothing else looks at the exit code: a tool that printed an error
    and exited 1 passes a test that only reads what it expected to read.
    """
    return exit_is(result, 0, name=name or '命令成功（退出码 0）')


def stdout(result: Any, name: str = None) -> Field:
    """stdout as written (the values of `mask=` replaced), to judge: `cli.stdout(r).contains('created')`, `cli.stdout(r).matches(r'^v\\d+')`."""
    return _stream(result, 'stdout', name)


def stderr(result: Any, name: str = None) -> Field:
    """stderr as written, to judge: `cli.stderr(r) == ''`."""
    return _stream(result, 'stderr', name)


def _stream(result: Any, which: str, name: Optional[str]) -> Field:
    _value = seen(result, which)
    if _value is MISSING or _value is None:
        return Field(which, MISSING, '{} was not captured'.format(which), name=name, src=Source.API)
    return that(_value, which, name=name, src=Source.API)


def lines(result: Any, name: str = None) -> Field:
    """
    stdout as a list of lines, without the line ends:
    `cli.lines(r) == ['v1.2.3']`, `cli.lines(r).len() == 3`, `cli.lines(r).contains('ok')`.
    """
    _value = seen(result, 'stdout')
    if _value is None or _value is MISSING:
        return Field('stdout lines', MISSING, 'stdout was not captured', name=name, src=Source.API)
    return that(_text(_value).splitlines(), 'stdout lines', name=name, src=Source.API)


def json_lines(result: Any, name: str = None) -> Field:
    """
    stdout as JSON Lines -- one JSON value a line, blank lines skipped -- to
    judge as a list: `cli.json_lines(r).each('level').is_in(['info', 'warn'])`.
    A line that is not JSON is a failed judgement naming the line, not an exception.
    """
    _value = seen(result, 'stdout')
    if _value is None or _value is MISSING:
        return Field('stdout json lines', MISSING, 'stdout was not captured', name=name, src=Source.API)
    _rows = []
    for _n, _line in enumerate(_text(_value).splitlines(), 1):
        if not _line.strip():
            continue
        try:
            _rows.append(json.loads(_line))
        except ValueError as exc:
            return Field('stdout json lines', MISSING,
                         'line {} of stdout is not JSON ({}): {!r}'.format(_n, exc, _line[:120]),
                         name=name, src=Source.API)
    return that(_rows, 'stdout json lines', name=name, src=Source.API)


def offers(result: Any, *names: str) -> List[Check]:
    """
    The tool's help lists each of `names` -- an option (`--json`) or a
    subcommand (`list`): `assert_all(cli.offers(cli.run(['shop', 'orders', '--help']), 'list', '--json'))`.

    A contract judgement, one for each name: what scripts and agents call
    the tool with is written down, and an option taken away fails as a
    contract change, not as whatever the first test using it happens to
    see. stdout and stderr are both read; tools differ in where they print
    help.

    - An option (a name starting with `-`) must stand as a word of its own:
      `--json` is not found in `--json-lines`. `--[no-]all`, as git writes
      it, lists both `--all` and `--no-all`.
    - A subcommand is an ordinary word, and help is full of those: `list`
      is not offered because a description reads "list and show orders".
      It must be where tools list subcommands -- the first word of a line,
      followed by its description or nothing (`  list    Show orders`,
      `  list, ls`), or one of a group of choices (`{list,show}`, `list |
      show`).
    """
    _help = '\n'.join(_text(_s) for _s in (seen(result, 'stdout'), seen(result, 'stderr')) if _s is not MISSING)
    if not names:
        raise ValueError('cli.offers() needs the options or subcommands to look for: with none, nothing is judged')
    # git writes an option and its negation as one word: `--[no-]all`
    _help = re.sub(r'--\[no-\]([\w-]+)', r'--\1 --no-\1', _help)
    _checks = []
    _of = getattr(result, 'command', '') or 'the command'
    for _name in (str(_n) for _n in names):
        if not _name.strip('-').strip():
            _found, _expr = False, 'an empty name ({!r}) is not something a tool offers'.format(_name)
        else:
            _found = _listed(_name, _help)
            _expr = '{} {} in the help of: {}'.format(_name, 'is' if _found else 'is not', _of)
        _checks.append(Check(name='帮助里列出 {}'.format(_name), ok=_found, expr=_expr,
                             src=Source.SCHEMA, claim='help lists {}'.format(_name)))
    return made.together(_checks)


LONG_OPTION = re.compile(r'(?<![\w-])(--[A-Za-z](?:[\w-]*\w)?)(?![\w-])')
"""A long option, whole: not `--no-` where help wrapped `--no-indent` across two lines."""
CHOICES = re.compile(r'\{([\w-]+(?:,[\w-]+)+)\}')
COMMANDS_HEADING = re.compile(r'^\s*(?:available\s+|positional\s+)?(?:sub)?commands?(?:\s+arguments)?\s*:?\s*$',
                              re.IGNORECASE)
COMMAND_LINE = re.compile(r'^(?P<indent>[ \t]+)(?P<names>[a-z][\w-]*(?:,\s*[a-z][\w-]*)*)(?:[ \t]{2,}\S.*)?$')


def _option_lines(text: str) -> List[str]:
    """
    The lines of a help that list options: the usage, with its indented continuation, and the
    lines that start with an option. Not the prose -- `pip install --help` mentions `--hash`, an
    option of requirements files, not of pip install; read from the prose it was an option of the
    tool, and its rewording a "taken away" (CR41). On git, pip, json.tool, venv, ls, curl and tar
    nothing else is lost.
    """
    _out, _usage = [], False
    for _line in text.splitlines():
        _stripped = _line.strip()
        if re.match(r'(?i)usage:', _stripped):
            _usage = True
        elif _usage and (not _stripped or not _line[:1].isspace()):
            _usage = False
        if _usage or _stripped.startswith('-'):
            _out.append(_line)
    return _out


def program_of(result: Any) -> str:
    """The program a result ran: `git` for git, `pip` for `python -m pip`."""
    _args = getattr(result, 'args', None) or []
    # each as the command line shows it: a path as its path, bytes decoded -- not str(b'git'), "b'git'"
    _args = _text(_args).split() if isinstance(_args, (str, bytes)) else \
        [_text(os.fspath(_a) if isinstance(_a, os.PathLike) else _a) for _a in _args]
    if not _args:
        return 'tool'
    _first = os.path.basename(_args[0])
    if _first.lower().startswith('python') and '-m' in _args[1:-1]:
        return _args[_args.index('-m', 1) + 1]
    return _first or 'tool'


def surface(result: Any, name: str = None):
    """
    What the tool's help offers, as a contract.Surface for `contract.no_breaking_change()`
    (docs/design/decisions/27): every long option of its usage and option lines (`--json`; git's
    `--[no-]all` as both), every
    subcommand of a group of choices (argparse's `{list,show}`), and every name listed under a
    `Commands:` heading (click, cobra, pip). Only what can be read without guessing at the help's
    layout: short options and subcommands written any other way are not part of it -- a missing
    one would be a false "taken away". `name` keys the baseline; by default the program's name.
    """
    from ipandora.core import contract
    _help = '\n'.join(_text(_s) for _s in (seen(result, 'stdout'), seen(result, 'stderr')) if _s is not MISSING)
    _help = re.sub(r'--\[no-\]([\w-]+)', r'--\1 --no-\1', _help)
    _surface = contract.Surface(kind='cli', name=name or program_of(result))
    for _line in _option_lines(_help):
        for _option in LONG_OPTION.findall(_line):
            _surface.items['option ' + _option] = {}
    for _group in CHOICES.findall(_help):
        for _command in _group.split(','):
            _surface.items['command ' + _command] = {}
    _lines = _help.splitlines()
    for _i, _line in enumerate(_lines):
        if not COMMANDS_HEADING.match(_line):
            continue
        for _entry in _lines[_i + 1:]:
            if not _entry.strip():
                break
            _m = COMMAND_LINE.match(_entry)
            if not _m:
                break
            for _command in re.split(r',\s*', _m.group('names')):
                _surface.items['command ' + _command] = {}
    if not _surface.items:
        _surface.notes.append('the help offers no long option and no subcommand this can read')
    return _surface


def _listed(name: str, text: str) -> bool:
    _n = re.escape(name)
    if name.startswith('-'):
        return bool(re.search(r'(?<![\w-]){}(?![\w-])'.format(_n), text))
    # the first word of a line, then a comma, its description two spaces on, or the line's end;
    # or one of a group: {a,b}, [a|b], a, b
    return bool(re.search(
        r'^[ \t]*{0}(?:[ \t]*,|[ \t]{{2,}}\S|[ \t]*$)|[{{|,(\[][ \t]*{0}(?:[ \t]*[}}|,)\]]|[ \t]{{2,}}\S|[ \t]*$)'.format(_n),
        text, re.M))


__all__ = ['run', 'Result', 'seen', 'exit_ok', 'exit_is', 'stdout', 'stderr', 'lines', 'json_lines', 'offers',
           'CommandNotFoundError', 'CommandNotExecutableError', 'CommandTimeoutError', 'CommandFailedError',
           'shown_args', 'shown_command', 'outcome', 'DEFAULT_TIMEOUT']
