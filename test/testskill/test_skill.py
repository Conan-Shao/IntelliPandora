# -*- coding: utf-8 -*-
"""
@File  : test_skill.py
@Time  : 2026-12-05

The agent skill (docs/design/decisions/26): that it is a valid skill in the
open Agent Skills format, that it says what the project template's AGENTS.md
says, and that `ipandora skill` and `ipandora init` put it where agents look
for it without overwriting what a project changed.

The format's rules checked here are the specification's
(agentskills.io/specification): `name` of lowercase letters, digits and
hyphens, at most 64, not starting or ending with a hyphen, no `--`, equal to
the directory's name; `description` 1 to 1024 characters; no fields beyond
the standard's (an agent that is not Claude Code may reject them); SKILL.md
under 500 lines; references written as relative paths, one level deep.
"""
import os
import re
import subprocess
import sys

import pytest
import yaml

from ipandora.run.commands import init, skill

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOURCE = os.path.join(REPO, 'src', 'ipandora', 'templates', 'skill', skill.NAME)
STANDARD_FIELDS = {'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'}
LINK = re.compile(r'\]\((?!https?://|#)(?P<path>[^)\s#]+)')


def frontmatter(text):
    assert text.startswith('---\n'), 'SKILL.md must begin with YAML frontmatter'
    _end = text.index('\n---\n', 4)
    return yaml.safe_load(text[4:_end]), text[_end + 5:]


class TestTheFormat:

    def test_the_frontmatter_follows_the_standard(self):
        _meta, _body = frontmatter(skill.files()['SKILL.md'])
        assert set(_meta) <= STANDARD_FIELDS, set(_meta) - STANDARD_FIELDS
        assert re.fullmatch(r'[a-z0-9]+(-[a-z0-9]+)*', _meta['name']) and len(_meta['name']) <= 64
        assert _meta['name'] == skill.NAME == os.path.basename(SOURCE)
        assert 1 <= len(_meta['description']) <= 1024
        assert all(isinstance(_k, str) and isinstance(_v, str) for _k, _v in _meta['metadata'].items())

    def test_the_version_is_the_frameworks(self, monkeypatch):
        from ipandora import version
        monkeypatch.setattr(version, 'get_latest_version', lambda: '9.8.7')
        _meta, _ = frontmatter(skill.files()['SKILL.md'])
        assert _meta['metadata']['intellipandora-version'] == '9.8.7'
        assert '{{version}}' not in ''.join(skill.files().values())

    def test_short_enough_to_load_whole(self):
        assert len(skill.files()['SKILL.md'].splitlines()) < 500

    def test_every_reference_is_there_and_one_level_deep(self):
        _files = skill.files()
        _links = [(_f, _m.group('path')) for _f, _t in _files.items() for _m in LINK.finditer(_t)]
        assert ('SKILL.md', 'references/writing.md') in _links
        for _from, _path in _links:
            _resolved = os.path.normpath(os.path.join(os.path.dirname(_from), _path)).replace(os.sep, '/')
            assert _resolved in _files, '{} links to {}, which the skill does not have'.format(_from, _path)
            assert _resolved.count('/') <= 1, '{} is more than one level deep'.format(_resolved)
        # every reference is linked from SKILL.md: one nobody points to is never read
        _from_skill = {_p for _f, _p in _links if _f == 'SKILL.md'}
        assert {_f for _f in _files if _f != 'SKILL.md'} <= _from_skill


class TestWhatItSays:

    def test_the_rules_are_the_ones_agents_md_has(self):
        # one rule changed in one of them and not the other is two rule books
        _agents = open(os.path.join(REPO, 'src', 'ipandora', 'templates', 'project', 'AGENTS.md'),
                       encoding='utf-8').read()

        def _rules(text):
            # the first table under the heading, row by row
            _lines = text[text.index('## 规则\n'):].splitlines()[1:]
            _first = next(_i for _i, _l in enumerate(_lines) if _l.startswith('|'))
            _end = next((_i for _i in range(_first, len(_lines)) if not _lines[_i].startswith('|')), len(_lines))
            return _lines[_first:_end]
        _ours = _rules(skill.files()['SKILL.md'])
        assert _ours and _ours == _rules(_agents)

    def test_where_it_says_to_read_a_failure_is_where_the_report_puts_it(self):
        # CR40: the skill said the terminal lists each failure's category; it does not, report.json does
        import inspect
        from ipandora.core.report import model
        from ipandora.core.runner import inventory
        _text = skill.files()['references/failures.md']
        for _name in ('report.json', 'no_passing_record', 'newly_failing', 'next_step', 'category', 'reason'):
            assert '`{}`'.format(_name) in _text, _name
        import dataclasses
        _fields = {_f.name for _f in dataclasses.fields(model.ReportCase)}
        assert {'next_step', 'category', 'confidence', 'reason', 'checks', 'exchanges'} <= _fields
        _inventory = inspect.getsource(inventory)
        assert "'no_passing_record'" in _inventory and "'newly_failing'" in _inventory
        # and what it says the terminal shows, the terminal shows
        from ipandora.run.commands.run import Command
        assert '每类最多 {} 条'.format(Command.SHOWN_PER_CATEGORY) in _text
        assert '"（从没通过过）"' in _text and "'（从没通过过）'" in inspect.getsource(Command)

    def test_every_category_triage_gives_is_explained(self):
        from ipandora.core.triage.category import Category
        _text = skill.files()['references/failures.md']
        for _name in ('DEFECT', 'CONTRACT', 'ENVIRONMENT', 'DATA', 'HARNESS', 'INJECTED', 'UNKNOWN'):
            assert '**{}**'.format(getattr(Category, _name)) in _text, _name


class TestInstall:

    def test_where_each_agent_looks(self, tmp_path):
        _written, _unchanged, _kept = skill.install(str(tmp_path))
        assert (_unchanged, _kept) == ([], [])
        for _target in ('.claude/skills/intellipandora', '.agents/skills/intellipandora'):
            assert (tmp_path / _target / 'SKILL.md').is_file()
            assert (tmp_path / _target / 'references' / 'failures.md').is_file()
        assert len(_written) == 2 * len(skill.files())
        assert skill.check(str(tmp_path)) == []

    def test_one_agent_only(self, tmp_path):
        skill.install(str(tmp_path), ['claude'])
        assert (tmp_path / '.claude/skills/intellipandora/SKILL.md').is_file()
        assert not (tmp_path / '.agents').exists()
        assert skill.check(str(tmp_path), ['claude']) == []
        assert skill.check(str(tmp_path), ['agents'])[0] == '.agents/skills/intellipandora/SKILL.md：没有'

    def test_again_changes_nothing(self, tmp_path):
        skill.install(str(tmp_path))
        _written, _unchanged, _kept = skill.install(str(tmp_path))
        assert _written == [] and _kept == [] and len(_unchanged) == 2 * len(skill.files())

    def test_what_a_project_changed_is_kept_unless_forced(self, tmp_path):
        skill.install(str(tmp_path))
        _mine = tmp_path / '.claude/skills/intellipandora/SKILL.md'
        _mine.write_text(_mine.read_text(encoding='utf-8') + '\n本项目的约定：金额一律用 Decimal。\n', encoding='utf-8')
        _written, _, _kept = skill.install(str(tmp_path))
        assert _kept == ['.claude/skills/intellipandora/SKILL.md'] and _written == []
        assert '金额一律用 Decimal' in _mine.read_text(encoding='utf-8')
        assert skill.check(str(tmp_path)) == ['.claude/skills/intellipandora/SKILL.md：和这个版本的框架带的不一样']
        _written, _, _ = skill.install(str(tmp_path), force=True)
        assert _written == ['.claude/skills/intellipandora/SKILL.md']
        assert skill.check(str(tmp_path)) == []

    def test_a_framework_upgrade_is_noticed(self, tmp_path, monkeypatch):
        skill.install(str(tmp_path))
        from ipandora import version
        monkeypatch.setattr(version, 'get_latest_version', lambda: '99.0.0')
        _problems = skill.check(str(tmp_path))
        assert '.agents/skills/intellipandora/SKILL.md：和这个版本的框架带的不一样' in _problems
        assert all('SKILL.md' in _p for _p in _problems)           # only the file that carries the version

    def test_init_installs_it_and_keeps_a_changed_copy(self, tmp_path):
        _written, _kept = init.generate(str(tmp_path))
        assert 'AGENTS.md' in _written and '.claude/skills/intellipandora/SKILL.md' in _written
        assert '.agents/skills/intellipandora/references/surfaces.md' in _written
        _mine = tmp_path / '.agents/skills/intellipandora/SKILL.md'
        _mine.write_text('# ours\n', encoding='utf-8')
        _written, _kept = init.generate(str(tmp_path))
        assert '.agents/skills/intellipandora/SKILL.md' in _kept and _mine.read_text(encoding='utf-8') == '# ours\n'


class TestTheCommand:

    def ipandora(self, *args, cwd):
        _env = dict(os.environ, PYTHONPATH=os.path.join(REPO, 'src'))
        return subprocess.run([sys.executable, '-c', 'import sys; from ipandora.run import command_line; '
                               'sys.argv = ["ipandora"] + sys.argv[1:]; command_line()'] + list(args),
                              cwd=str(cwd), env=_env, capture_output=True, text=True, timeout=120)

    def test_install_then_check(self, tmp_path):
        _r = self.ipandora('skill', '--check', cwd=tmp_path)
        assert _r.returncode == 1 and '.claude/skills/intellipandora/SKILL.md：没有' in _r.stdout
        _r = self.ipandora('skill', cwd=tmp_path)
        assert _r.returncode == 0 and '写入  .agents/skills/intellipandora/SKILL.md' in _r.stdout
        _r = self.ipandora('skill', '--check', cwd=tmp_path)
        assert _r.returncode == 0 and '技能是最新的' in _r.stdout

    def test_into_another_directory_for_one_agent(self, tmp_path):
        _project = tmp_path / 'shop-tests'
        _project.mkdir()
        _r = self.ipandora('skill', str(_project), '--agent', 'agents', cwd=tmp_path)
        assert _r.returncode == 0, _r.stderr
        assert (_project / '.agents/skills/intellipandora/SKILL.md').is_file() and not (_project / '.claude').exists()
