# -*- coding: utf-8 -*-
"""
@Author: Shao Feng
@File  : _readme.py
@Time  : 2026-11-08

README.md as PyPI shows it. GitHub resolves a relative path in the README
against the repository; PyPI resolves it against pypi.org/project/..., where
there is nothing: v1.11.0's page showed four broken images and dead links.
Every relative target is made absolute, pinned to the release's tag, so a
version's page shows what that version shipped:

- an image (.svg .png .jpg .jpeg .gif .webp) -> raw.githubusercontent.com,
  which serves SVG as image/svg+xml, as PyPI's image proxy requires;
- anything else -> its page on github.com.

Anchors (#...), absolute URLs and mailto: are left as they are, and so is
everything inside a fenced code block: a code sample showing a Markdown link
is shown as written (CR24).

setup.py loads this file by path (no package import at build time), so it
uses the standard library only.
"""
import re

REPOSITORY = 'Conan-Shao/IntelliPandora'
IMAGES = ('.svg', '.png', '.jpg', '.jpeg', '.gif', '.webp')

_TARGET = re.compile(r'\]\((?P<target>[^)\s]+)(?P<title>\s+"[^"]*")?\)')
_ABSOLUTE = re.compile(r'^(?:[a-z][a-z0-9+.-]*:|#|//)', re.IGNORECASE)
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})')


def absolute(target: str, ref: str, repository: str = REPOSITORY) -> str:
    """`target` as an absolute URL at `ref` (a tag), or unchanged if it already is one."""
    if _ABSOLUTE.match(target):
        return target
    _path, _, _anchor = target.partition('#')
    _path = _path[2:] if _path.startswith('./') else _path.lstrip('/')
    if _path.lower().endswith(IMAGES):
        _url = 'https://raw.githubusercontent.com/{}/{}/{}'.format(repository, ref, _path)
    else:
        _url = 'https://github.com/{}/blob/{}/{}'.format(repository, ref, _path)
    return _url + ('#' + _anchor if _anchor else '')


def for_pypi(text: str, version: str, repository: str = REPOSITORY) -> str:
    """README.md with every relative link and image pinned to the tag v<version>, outside code blocks."""
    _ref = 'v' + version

    def _pinned(line: str) -> str:
        return _TARGET.sub(lambda m: '](' + absolute(m.group('target'), _ref, repository)
                           + (m.group('title') or '') + ')', line)
    _out, _fence = [], ''
    for _line in text.splitlines(keepends=True):
        _m = _FENCE.match(_line)
        if _m and not _fence:
            _fence = _m.group(1)[0] * len(_m.group(1))     # closed by the same character, at least as long
        elif _m and _fence and _m.group(1).startswith(_fence) and not _line.strip()[len(_m.group(1)):]:
            _fence = ''
        elif not _fence:
            _line = _pinned(_line)
        _out.append(_line)
    return ''.join(_out)
