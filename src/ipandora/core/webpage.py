# -*- coding: utf-8 -*-
"""
@File  : webpage.py
@Time  : 2026-11-28

A web page inside an app, whatever the platform drives it with: what names an
element in its HTML, what a CSS selector calls the element it looks for, and
the page's JavaScript console as a failed case keeps it. Shared by the iOS web
view (core/ios.py, Appium's contexts) and the Android one (core/android.py,
chromedriver), so a lookup in a page is judged the same way on both.
"""
import json
import re
from typing import Any, Dict, List

HTML_NAMES = ('id', 'name', 'aria-label', 'data-testid', 'data-test', 'placeholder', 'title', 'alt', 'value')
"""Attributes of an HTML element that name it, as a locator in the page would."""
CONSOLE_LINES = 200
"""Lines of a web view's JavaScript console kept with a failed case."""
CHROME_LEVELS = {'SEVERE': 'error', 'WARNING': 'warning', 'INFO': 'info', 'DEBUG': 'debug'}
"""Chrome's browser log levels, as the console names them."""


def css_names(selector: Any) -> List[str]:
    """
    What a CSS selector calls the element: `#login`, `[name="user"]`,
    `[aria-label='Pay']`, `[data-testid=pay]` -- an id or an attribute's value.
    """
    if not isinstance(selector, str) or not selector.strip():
        return []
    return [_v for _q in re.findall(r'#([A-Za-z_][\w-]*)|\[[\w-]+[*^$~|]?=\s*(?:"([^"]+)"|\'([^\']+)\'|([^\]\s]+))\s*\]',
                                   selector) for _v in _q if _v]


class _Named(object):
    """HTML elements by what names them: the attributes in HTML_NAMES, and their own text."""

    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}

    def __init__(self, wanted):
        from html.parser import HTMLParser
        self.wanted, self.found, self.open = wanted, [], []
        _self = self

        class _Parser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                _self.start(tag, dict(attrs))

            def handle_startendtag(self, tag, attrs):
                _self.start(tag, dict(attrs))
                _self.end(tag)

            def handle_endtag(self, tag):
                _self.end(tag)

            def handle_data(self, data):
                for _element in _self.open:
                    _element['text'] += data
        self.parser = _Parser(convert_charrefs=True)

    def start(self, tag, attrs):
        for _attr in HTML_NAMES:
            _v = (attrs.get(_attr) or '').strip()
            if _v and _v.lower() in self.wanted:
                self.found.append({'role': tag, 'name': _v, 'attribute': _attr})
                break
        if tag not in self.VOID:
            self.open.append({'tag': tag, 'text': ''})

    def end(self, tag):
        while self.open:
            _element = self.open.pop()
            _text = ' '.join(_element['text'].split())
            if _text and _text.lower() in self.wanted and tag not in ('script', 'style'):
                self.found.append({'role': _element['tag'], 'name': _text, 'attribute': 'text'})
            if _element['tag'] == tag:
                break


def same_name_html(page: str, names: List[str]) -> List[Dict[str, str]]:
    """Elements of a web page named one of `names`: by an attribute in HTML_NAMES, or by their own text."""
    if not names or not page:
        return []
    _named = _Named({_n.lower() for _n in names})
    _named.parser.feed(page)
    _named.parser.close()
    return _named.found


def console_text(entries: List[str]) -> str:
    """
    A web view's JavaScript console, one line an entry -- `[error] text
    (url:line)` -- errors and warnings first, the room left to the latest of
    the rest; at most CONSOLE_LINES, in their order. An entry is Web
    Inspector's JSON (Appium's `safariConsole` log, iOS), a Chrome browser log
    entry (`get_log('browser')`, Android: a dict, its level SEVERE / WARNING /
    INFO), or plain text.
    """
    _lines, _loud = [], []
    for _entry in entries or []:
        if isinstance(_entry, dict):
            _m = _entry
        else:
            try:
                _m = json.loads(_entry)
            except (TypeError, ValueError):
                _m = None
        if isinstance(_m, dict):
            _level = str(_m.get('level') or 'log')
            _level = CHROME_LEVELS.get(_level, _level)
            _where = ' ({}:{})'.format(_m['url'], _m.get('line', '')) if _m.get('url') else ''
            _said = str(_m.get('text') or _m.get('message') or '').strip()
            _line = '[{}] {}{}'.format(_level, _said, _where) if _said or _where else ''
        else:
            _level, _line = 'log', str(_entry).strip()
        if not _line:
            continue
        if _level in ('error', 'warning') or 'Uncaught' in _line:
            _loud.append(len(_lines))
        _lines.append(_line)
    _kept = set(_loud[:CONSOLE_LINES])
    _room = CONSOLE_LINES - len(_kept)
    _rest = [_i for _i in range(len(_lines)) if _i not in _kept]
    _kept |= set(_rest[len(_rest) - _room:] if _room > 0 else [])
    return '\n'.join(_lines[_i] for _i in sorted(_kept))


__all__ = ['HTML_NAMES', 'CONSOLE_LINES', 'CHROME_LEVELS', 'css_names', 'same_name_html', 'console_text']
