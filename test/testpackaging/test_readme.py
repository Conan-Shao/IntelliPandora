# -*- coding: utf-8 -*-
"""
@File  : test_readme.py
@Time  : 2026-11-08

README.md as PyPI shows it (src/ipandora/_readme.py): v1.11.0's PyPI page
showed broken images and dead links, because PyPI resolves the README's
relative paths against pypi.org.
"""
import os
import re

from ipandora import _readme

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_images_go_to_raw_and_documents_to_their_page_at_the_tag():
    _text = ('![arch](docs/dev/static/architecture.svg)\n'
             '[report](docs/security/report.md) [why](./docs/guide/why.md#x "title")\n'
             '[![CI](https://github.com/o/r/badge.svg)](docs/security/report.md)\n'
             '[top](#install) [mail](mailto:a@b.c) [ext](https://example.com/a.md)')
    assert _readme.for_pypi(_text, '1.2.3') == (
        '![arch](https://raw.githubusercontent.com/Conan-Shao/IntelliPandora/v1.2.3/docs/dev/static/architecture.svg)\n'
        '[report](https://github.com/Conan-Shao/IntelliPandora/blob/v1.2.3/docs/security/report.md) '
        '[why](https://github.com/Conan-Shao/IntelliPandora/blob/v1.2.3/docs/guide/why.md#x "title")\n'
        '[![CI](https://github.com/o/r/badge.svg)](https://github.com/Conan-Shao/IntelliPandora/blob/v1.2.3/'
        'docs/security/report.md)\n'
        '[top](#install) [mail](mailto:a@b.c) [ext](https://example.com/a.md)')


def test_the_readme_has_nothing_relative_left_and_every_target_exists():
    _readme_text = open(os.path.join(ROOT, 'README.md'), encoding='utf-8').read()
    _out = _readme.for_pypi(_readme_text, '9.9.9')
    _targets = re.findall(r'\]\(([^)\s]+)', _out)
    assert _targets and all(re.match(r'(https?:|#|mailto:)', _t) for _t in _targets), _targets
    # every path rewritten points at a file the repository has
    _prefixes = ('https://raw.githubusercontent.com/Conan-Shao/IntelliPandora/v9.9.9/',
                 'https://github.com/Conan-Shao/IntelliPandora/blob/v9.9.9/')
    _paths = [_t.split(_p, 1)[1].split('#')[0] for _t in _targets for _p in _prefixes if _t.startswith(_p)]
    assert len(_paths) >= 4
    assert [_p for _p in _paths if not os.path.exists(os.path.join(ROOT, _p))] == []


def test_setup_uses_it():
    _setup = open(os.path.join(ROOT, 'setup.py'), encoding='utf-8').read()
    assert "_readme['for_pypi'](LONG_DESCRIPTION, version)" in _setup


def test_code_blocks_are_shown_as_written():
    # CR24: a code sample showing a Markdown link was rewritten too, so PyPI showed different code
    _text = ('[a](docs/a.md)\n'
             '````markdown\n[b](docs/b.md)\n```\nstill code: a shorter fence does not close, [c](docs/c.md)\n````\n'
             '[d](docs/d.md)\n'
             '  ~~~~\n[e](docs/e.md)\n```\n[f](docs/f.md)\n~~~~~\n[g](docs/g.md)\n')
    _out = _readme.for_pypi(_text, '1.0.0')
    _blob = 'https://github.com/Conan-Shao/IntelliPandora/blob/v1.0.0/'
    for _kept in ('[b](docs/b.md)', '[c](docs/c.md)', '[e](docs/e.md)', '[f](docs/f.md)'):
        assert _kept in _out
    for _pinned in ('a', 'd', 'g'):
        assert '[{0}]({1}docs/{0}.md)'.format(_pinned, _blob) in _out
    assert _out.count('\n') == _text.count('\n')


def test_root_relative_paths_anchors_and_another_repository():
    # R6: a leading '/', the anchor, and the repository argument were not exercised
    assert _readme.absolute('/docs/a.md#part-2', 'v1.0.0') == \
        'https://github.com/Conan-Shao/IntelliPandora/blob/v1.0.0/docs/a.md#part-2'
    assert _readme.absolute('docs/static/x.png', 'v1.0.0', 'o/r') == \
        'https://raw.githubusercontent.com/o/r/v1.0.0/docs/static/x.png'
    # an image with an anchor is still an image: the anchor is split off before the suffix is read
    assert _readme.absolute('docs/x.svg#frag', 'v1.0.0') == \
        'https://raw.githubusercontent.com/Conan-Shao/IntelliPandora/v1.0.0/docs/x.svg#frag'
    assert _readme.absolute('docs/dir/', 'v1.0.0') == 'https://github.com/Conan-Shao/IntelliPandora/blob/v1.0.0/docs/dir/'
    assert _readme.for_pypi('[a](docs/a.md)', '2.0.0', repository='o/r') == '[a](https://github.com/o/r/blob/v2.0.0/docs/a.md)'
