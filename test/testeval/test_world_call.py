# -*- coding: utf-8 -*-
"""
@File  : test_world_call.py
@Time  : 2026-12-16

A world whose call() lets a tool's argument fill its tool-name parameter
(CR62) is warned about when a trial or a reference's replay gets it
(docs/design/decisions/31 §B3): warned, not refused -- it works for every
other tool.
"""
import functools
import types
import warnings

import pytest

from ipandora.core.eval import dialogue, standard
from ipandora.core.eval.dataset import Dataset, Task
from ipandora.core.eval.run import TASK, evaluate
from ipandora.core.eval.standard import WorldCallWarning
from ipandora.core.eval.trial import NO_VERDICT, AgentResult, TaskError


class _Clashing:
    def __init__(self, task=None):
        self.closed = False

    def snapshot(self):
        return {}

    def call(self, name, **args):
        return {'ok': True}

    def close(self):
        self.closed = True


class _Positional(_Clashing):
    def call(self, name, /, **args):
        return {'ok': True}


class _Tool(_Clashing):
    def call(self, tool, **args):
        return {'ok': True}


class _Explicit(_Clashing):
    def call(self, name, order_id=None):
        return {'ok': True}


class _KeywordOnly(_Clashing):
    def call(self, *, name, **args):
        return {'ok': True}


def _dispatch(shop, name, **args):
    return {'ok': True}


def _worlds_module():
    """A user's module of worlds, made fresh: its warning registry starts empty."""
    _module = types.ModuleType('shop.worlds')
    exec(compile('class Shop:\n'
                 '    def __init__(self, task=None):\n'
                 '        pass\n'
                 '    def snapshot(self):\n'
                 '        return {}\n'
                 '    def call(self, name, **args):\n'
                 '        return {"ok": True}\n', 'worlds.py', 'exec'), _module.__dict__)
    return _module


def _converse(world, **kw):
    _t = Task(id='t', input={'opening': 'hi'}, expected={}, **kw)
    return standard.converse(_t, world, lambda w: (lambda m: dialogue.Reply('好', done=True)))


def _warned(call):
    with warnings.catch_warnings(record=True) as _seen:
        warnings.simplefilter('always')
        call()
    return [str(_w.message) for _w in _seen if issubclass(_w.category, WorldCallWarning)]


class TestWarned:

    def test_a_world_without_the_slash(self):
        [_message] = _warned(lambda: _converse(_Clashing))
        assert _message == ("_Clashing.call(name, **...): a tool with an argument called 'name' cannot be called "
                            "-- the argument fills the tool-name parameter (\"got multiple values\"). Write it "
                            "call(self, name, /, **args): the \"/\" makes the tool name positional only")

    def test_whatever_the_parameter_is_called(self):
        [_message] = _warned(lambda: _converse(_Tool))
        assert _message.startswith("_Tool.call(tool, **...): a tool with an argument called 'tool'")

    def test_on_the_references_replay_too(self):
        _t = Task(id='t', expected={'called': ['refund']})
        [_message] = _warned(lambda: standard.grade(_t, AgentResult(output=[['refund', {}]], is_reference=True),
                                                    world=_Clashing))
        assert _message.startswith('_Clashing.call(name, **...)')

    def test_it_points_at_the_call_definition(self):
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            _converse(_Clashing)
        [_w] = [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]
        assert (_w.filename, _w.lineno) == (__file__, _Clashing.call.__code__.co_firstlineno)

    def test_a_wrapped_call_points_at_the_wrapped_definition(self):
        def _logged(f):
            @functools.wraps(f)
            def _wrapper(*a, **k):
                return f(*a, **k)
            return _wrapper

        class _Logged(_Clashing):
            @_logged
            def call(self, name, **args):
                return {'ok': True}
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            standard._check_call(_Logged())
        [_w] = [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]
        assert _w.lineno == _Logged.call.__wrapped__.__code__.co_firstlineno

    def test_once_per_definition_however_many_trials(self):
        # the default filter: one warning for a world's call(), not one per task and trial;
        # remembered where warnings.warn() would, in the defining module's __warningregistry__
        _module = _worlds_module()
        with warnings.catch_warnings(record=True) as _seen:
            warnings.resetwarnings()
            warnings.simplefilter('default', WorldCallWarning)
            for _ in range(3):
                _converse(_module.Shop)
        assert len([_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]) == 1
        assert any(_key[1] is WorldCallWarning for _key in _module.__warningregistry__ if _key != 'version')

    def test_a_filter_by_the_defining_module(self):
        _module = _worlds_module()
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            warnings.filterwarnings('ignore', category=WorldCallWarning, module=r'shop\.worlds$')
            _converse(_module.Shop)
        assert [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)] == []

    def test_a_callable_object_points_at_its_call(self):
        class _Dispatch:
            def __call__(self, name, **args):
                return {'ok': True}

        class _Object(_Clashing):
            call = _Dispatch()
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            standard._check_call(_Object())
        [_w] = [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]
        assert str(_w.message).startswith("_Object.call(name, **...)")
        assert (_w.filename, _w.lineno) == (__file__, _Dispatch.__call__.__code__.co_firstlineno)

    def test_a_partial_is_warned_about_where_it_is_checked(self):
        class _Partial(_Clashing):
            def __init__(self, task=None):
                super().__init__(task)
                self.call = functools.partial(_dispatch, 'shop')
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            standard._check_call(_Partial())
        [_w] = [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]
        assert str(_w.message).startswith("_Partial.call(name, **...)")
        assert _w.filename == standard.__file__

    def test_the_world_is_still_closed_when_the_warning_is_an_error(self):
        _made = []

        def _world(task):
            _made.append(_Clashing())
            return _made[-1]
        with warnings.catch_warnings():
            warnings.simplefilter('error', WorldCallWarning)
            with pytest.raises(TaskError) as _raised:
                _converse(_world)
        assert isinstance(_raised.value.__cause__, WorldCallWarning)
        assert str(_raised.value).startswith('_Clashing.call(name, **...)')
        assert _made[0].closed

    def test_made_an_error_it_is_the_tasks_not_retried(self):
        # CR67: as an error it was any exception from the agent -- infrastructure, retried
        def _agent(task):
            return standard.converse(task, _Clashing, lambda w: (lambda m: dialogue.Reply('好', done=True)))
        _ds = Dataset(name='d', version='1', tasks=[Task(id='t', input={'opening': 'hi'}, expected={'state': {}})])
        with warnings.catch_warnings():
            warnings.simplefilter('error', WorldCallWarning)
            _run = evaluate(_ds, _agent, standard.grade, trials=1, infra_retries=2, check_references=False)
        [_trial] = _run.trials
        assert (_trial.status, _trial.category, _trial.infra_errors) == (NO_VERDICT, TASK, [])
        assert _trial.error.startswith("the task cannot be run: _Clashing.call(name, **...)")

    def test_made_an_error_on_the_references_replay_it_is_the_tasks(self):
        _t = Task(id='t', expected={'called': ['refund']})
        with warnings.catch_warnings():
            warnings.simplefilter('error', WorldCallWarning)
            with pytest.raises(TaskError):
                standard.grade(_t, AgentResult(output=[['refund', {}]], is_reference=True), world=_Clashing)

    def test_a_world_from_code_without_a_module_name(self):
        # CR67: exec() into a bare dict leaves no __name__; looking it up raised KeyError and failed the trial
        _globals = {}
        exec(compile('class Bare:\n'
                     '    def call(self, name, **args):\n'
                     '        return {}\n', 'bare.py', 'exec'), _globals)
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            warnings.filterwarnings('ignore', category=WorldCallWarning, module='bare')
            standard._check_call(_globals['Bare']())
        [_w] = [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]
        assert (_w.filename, _w.lineno) == ('bare.py', 2)
        # the module warnings.warn() would give it, not one made from the file name
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            warnings.filterwarnings('ignore', category=WorldCallWarning, module='<string>')
            standard._check_call(_globals['Bare']())
        assert [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)] == []

    def test_code_without_globals_is_warned_about_where_it_is_checked(self):
        class _Coded:
            __code__ = _dispatch.__code__

            def __call__(self, name, **args):
                return {}

        class _World(_Clashing):
            call = _Coded()
        with warnings.catch_warnings(record=True) as _seen:
            warnings.simplefilter('always')
            standard._check_call(_World())
        [_w] = [_w for _w in _seen if issubclass(_w.category, WorldCallWarning)]
        assert _w.filename == standard.__file__

class TestNotWarned:

    @pytest.mark.parametrize('world', [_Positional, _Explicit, _KeywordOnly])
    def test_a_world_that_cannot_clash(self, world):
        assert _warned(lambda: _converse(world)) == []

    def test_a_world_without_call_or_with_an_unreadable_one(self):
        class _NoCall(_Clashing):
            call = None

        class _Builtin(_Clashing):
            call = staticmethod(print)
        assert _warned(lambda: standard._check_call(_NoCall())) == []
        assert _warned(lambda: standard._check_call(_Builtin())) == []

    def test_the_frameworks_own_worlds(self):
        from ipandora.core.eval import tool_faults
        assert _warned(lambda: standard._check_call(tool_faults.Faulty(_Positional(), []))) == []
        for _module, _class in (('ipandora.core.eval.browser_world', 'BrowserWorld'),
                                ('ipandora.core.eval.mcp_world', 'McpWorld')):
            _cls = getattr(pytest.importorskip(_module), _class)
            _first = list(__import__('inspect').signature(_cls.call).parameters.values())[1]
            assert _first.kind is __import__('inspect').Parameter.POSITIONAL_ONLY


class TestFaultsDeclaredWrongly:

    def test_still_close_the_world(self):
        # a task whose faults are wrong raised before the world was ever closed
        _made = []

        def _world(task):
            _made.append(_Positional())
            return _made[-1]
        with pytest.raises(Exception, match='initial_state.faults'):
            _converse(_world, initial_state={'faults': 'x'})
        assert _made[0].closed
