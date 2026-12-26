# -*- coding: utf-8 -*-
"""
@File  : conftest.py
@Time  : 2026-12-26

An environment as `pip install intellipandora[...]` leaves it (decision 35
§A1): the wheel built from this tree, and the packages its own metadata asks
for -- not the ones this test environment happens to carry.

Without the network: the packages are linked in from the environment the tests
run in, each one checked against the range the wheel declares. A range that no
longer allows the version the tests run with fails here, which is how
`mcp<2` would have been seen (setup.py): everything else is an editable install
beside every extra.
"""
import importlib.util
import os
import subprocess
import sys
import venv
from email.parser import Parser
from importlib import metadata

import pytest
from packaging.requirements import Requirement

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAME = 'intellipandora'


class NotHere(Exception):
    """A package the wheel asks for is not in the environment the tests run in."""


def needed(requires, extras=()):
    """{name: Distribution} of `requires` and all they need in turn, each in the range asked for."""
    _found, _done = {}, set()

    def _add(lines, extras, asked_by):
        for _line in lines or ():
            _r = Requirement(_line)
            if _r.marker and not any(_r.marker.evaluate({'extra': _e}) for _e in (extras or ('',))):
                continue
            _key = (_r.name.lower().replace('_', '-'), tuple(sorted(_r.extras)))
            if _key in _done:
                continue
            _done.add(_key)
            try:
                _dist = metadata.distribution(_r.name)
            except metadata.PackageNotFoundError:
                raise NotHere('{} (needed by {})'.format(_r.name, asked_by)) from None
            assert _r.specifier.contains(_dist.version, prereleases=True), \
                '{} asks for {}, and the tests run with {} {}: users get another version'.format(
                    asked_by, _r, _r.name, _dist.version)
            _found[_key[0]] = _dist
            _add(_dist.requires, _r.extras, _r.name)
    _add(requires, extras, NAME)
    return _found


class Installed:
    """A virtual environment with the wheel and what it needs, nothing else."""

    def __init__(self, root, wheel, requires, extras=()):
        self.root = str(root)
        _packages = needed(requires, extras)            # first: NotHere before anything is made
        venv.create(self.root, with_pip=False)
        self.python = os.path.join(self.root, 'bin', 'python')
        self.site = os.path.join(self.root, 'lib', 'python{}.{}'.format(*sys.version_info[:2]), 'site-packages')
        for _dist in _packages.values():
            for _file in _dist.files or ():
                _from = str(_dist.locate_file(_file))
                if '..' in _file.parts or _file.suffix == '.pyc' or not os.path.isfile(_from):
                    continue                            # scripts, caches
                _to = os.path.join(self.site, *_file.parts)
                os.makedirs(os.path.dirname(_to), exist_ok=True)
                if not os.path.lexists(_to):
                    os.symlink(_from, _to)
        # without PYTHONPATH: pip counts what it finds there as installed, and a src/ with an egg-info
        # left by a build made it skip the wheel (CR86)
        subprocess.run([sys.executable, '-m', 'pip', '--python', self.python, 'install', '-q', '--no-index',
                        '--no-deps', '--no-compile', wheel], check=True, capture_output=True, cwd=self.root,
                       env={_k: _v for _k, _v in os.environ.items() if not _k.startswith('PYTHON')})
        assert os.path.isfile(os.path.join(self.root, 'bin', 'ipandora')), 'pip did not install the wheel'

    def env(self, home):
        """This machine's settings kept out: PYTHONPATH would bring the source tree back."""
        _env = {_k: _v for _k, _v in os.environ.items() if not _k.startswith(('PYTHON', 'IPANDORA_', 'PYTEST_'))}
        return dict(_env, HOME=str(home), PATH=os.path.dirname(self.python) + os.pathsep + _env.get('PATH', ''))

    def ipandora(self, *args, cwd, timeout=120):
        """The command as installed: the script pip wrote."""
        return subprocess.run([os.path.join(self.root, 'bin', 'ipandora')] + list(args), cwd=str(cwd),
                              env=self.env(cwd), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout)

    def run_python(self, code, cwd):
        return subprocess.run([self.python, '-c', code], cwd=str(cwd), env=self.env(cwd), capture_output=True,
                              text=True, timeout=120)


class Wheel:
    def __init__(self, path):
        import zipfile
        self.path = path
        with zipfile.ZipFile(path) as _z:
            _name = next(_n for _n in _z.namelist() if _n.endswith('.dist-info/METADATA'))
            _meta = Parser().parsestr(_z.read(_name).decode('utf-8'))
        self.version = _meta['Version']
        self.requires = _meta.get_all('Requires-Dist') or []
        self.extras = _meta.get_all('Provides-Extra') or []

    def install(self, root, *extras):
        """
        Installed with these extras. Skipped where the environment lacks one of their packages --
        CI's test-without-ai has fewer; IPANDORA_REQUIRE_INSTALL makes that a failure.
        """
        try:
            return Installed(root, self.path, self.requires, extras)
        except NotHere as exc:
            _why = '[{}] cannot be installed from this environment: no {}'.format(','.join(extras), exc)
            if os.environ.get('IPANDORA_REQUIRE_INSTALL') or not extras:
                pytest.fail(_why)
            pytest.skip(_why)


@pytest.fixture(scope='session')
def wheel(tmp_path_factory):
    _spec = importlib.util.spec_from_file_location('check_packaging', os.path.join(
        REPO, 'scripts', 'check_packaging.py'))
    _packaging = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_packaging)
    _dir = tmp_path_factory.mktemp('wheel')
    _tree = _packaging._clean_copy(str(_dir))           # nothing stale from this checkout
    # the backend pyproject.toml names, from the lock: `build` is not in it
    subprocess.run([sys.executable, '-c', 'import sys; from setuptools import build_meta; '
                                          'build_meta.build_wheel(sys.argv[1])', str(_dir)],
                   cwd=_tree, check=True, capture_output=True)
    return Wheel(str(next(_dir.glob('*.whl'))))


@pytest.fixture(scope='session')
def core(wheel, tmp_path_factory):
    """`pip install intellipandora`, no extra."""
    return wheel.install(tmp_path_factory.mktemp('core') / 'env')
