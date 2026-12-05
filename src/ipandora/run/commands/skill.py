# -*- coding: utf-8 -*-
"""
@File  : skill.py
@Time  : 2026-12-05

`ipandora skill`: install the agent skill that teaches a coding agent how to
write cases with this framework (docs/design/decisions/26) into a project --
an existing one too, which `ipandora init` and its AGENTS.md never reach.

The skill is in the open Agent Skills format (a directory with SKILL.md and
references/). Agents look for it in different places: Claude Code reads
`.claude/skills/`, Codex and others that follow the standard read
`.agents/skills/`. Both get a copy by default.
"""
import os
import sys
from argparse import Namespace
from typing import Dict, List, Tuple

from ipandora.run.commandbase import CommandBase

NAME = 'intellipandora'
"""The skill's name: its directory, and `name:` in SKILL.md (the format requires the two to match)."""

TARGETS = {'claude': '.claude/skills', 'agents': '.agents/skills'}
"""Where each kind of agent looks for a project's skills, relative to the project."""


def files() -> Dict[str, str]:
    """{path inside the skill: text}, `{{version}}` replaced by this framework's version."""
    from importlib import resources
    from ipandora.version import get_latest_version
    _version = get_latest_version()
    _root = resources.files('ipandora') / 'templates' / 'skill' / NAME
    _out = {}

    def _walk(node, prefix=''):
        for _child in sorted(node.iterdir(), key=lambda c: c.name):
            if _child.is_dir():
                if _child.name != '__pycache__':
                    _walk(_child, prefix + _child.name + '/')
            else:
                _out[prefix + _child.name] = _child.read_text(encoding='utf-8').replace('{{version}}', _version)
    _walk(_root)
    return _out


def _where(directory: str, agents: List[str]) -> List[Tuple[str, str]]:
    return [(_a, os.path.join(directory, *TARGETS[_a].split('/'), NAME)) for _a in agents]


def install(directory: str, agents: List[str] = None, force: bool = False):
    """
    Write the skill into `directory` for each of `agents` (default: all). A file that is
    there and differs is kept unless `force` -- someone may have adapted it to the project.
    Returns (written, unchanged, kept), each a list of paths relative to `directory`.
    """
    _written, _unchanged, _kept = [], [], []
    _files = files()
    for _agent, _dir in _where(directory, agents or list(TARGETS)):
        for _rel, _text in _files.items():
            _path = os.path.join(_dir, *_rel.split('/'))
            _shown = os.path.relpath(_path, directory).replace(os.sep, '/')
            if os.path.exists(_path):
                with open(_path, encoding='utf-8') as _f:
                    _same = _f.read() == _text
                if _same:
                    _unchanged.append(_shown)
                    continue
                if not force:
                    _kept.append(_shown)
                    continue
            os.makedirs(os.path.dirname(_path), exist_ok=True)
            with open(_path, 'w', encoding='utf-8') as _f:
                _f.write(_text)
            _written.append(_shown)
    return _written, _unchanged, _kept


def check(directory: str, agents: List[str] = None) -> List[str]:
    """
    What is missing or different in the installed copies, one line each; [] when every copy
    is the one this framework version would install. For CI after an upgrade.
    """
    _problems = []
    _files = files()
    for _agent, _dir in _where(directory, agents or list(TARGETS)):
        for _rel, _text in _files.items():
            _path = os.path.join(_dir, *_rel.split('/'))
            _shown = os.path.relpath(_path, directory).replace(os.sep, '/')
            if not os.path.exists(_path):
                _problems.append('{}：没有'.format(_shown))
                continue
            with open(_path, encoding='utf-8') as _f:
                if _f.read() != _text:
                    _problems.append('{}：和这个版本的框架带的不一样'.format(_shown))
    return _problems


class Command(CommandBase):
    """Install the agent skill into a project (docs/design/decisions/26)."""

    def handle(self, options: Namespace):
        _dir = os.path.abspath(options.directory)
        _agents = list(TARGETS) if options.agent == 'all' else [options.agent]
        if options.check:
            _problems = check(_dir, _agents)
            for _p in _problems:
                print('  {}'.format(_p))
            if _problems:
                print('\n  技能和这个版本的框架不一致：ipandora skill --force 更新（会覆盖本地改动）')
                sys.exit(1)
            print('  技能是最新的')
            sys.exit(0)
        _written, _unchanged, _kept = install(_dir, _agents, force=options.force)
        print('')
        for _f in _written:
            print('  写入  {}'.format(_f))
        if _unchanged:
            print('  未变  {} 个文件已是最新'.format(len(_unchanged)))
        for _f in _kept:
            print('  保留  {}（和框架带的不一样，未覆盖；用 --force 覆盖）'.format(_f))
        print('')
        print('  Claude Code 读 .claude/skills/，Codex 等遵循 Agent Skills 标准的 agent 读 .agents/skills/。')
        print('  把它们和用例一起提交；升级框架后 ipandora skill --check 会提示更新。')
        print('')
        sys.exit(0)

    @property
    def help(self):
        return 'install the agent skill that teaches coding agents to write cases with this framework'

    @property
    def sub_command_name(self):
        return 'skill'

    def add_arguments(self):
        self.parser.add_argument(
            'directory', nargs='?', default='.',
            help='the project to install it into. Default: the current directory')
        self.parser.add_argument(
            '--agent', choices=sorted(TARGETS) + ['all'], default='all',
            help='claude: .claude/skills/ (Claude Code). agents: .agents/skills/ (Codex and other agents '
                 'that follow the Agent Skills standard). Default: all')
        self.parser.add_argument(
            '--force', action='store_true',
            help='overwrite files that differ from the ones this version brings. Without it they are kept')
        self.parser.add_argument(
            '--check', action='store_true',
            help='write nothing; exit 1 when a copy is missing or differs from this version\'s')
