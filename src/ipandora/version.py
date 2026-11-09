# -*- coding: utf-8 -*-
# @Author: Shao Feng
# @File  : version.py
# @Time  : 2024-04-17
import re
import os


# A heading is a line underlined by a line of '=' alone. The old pattern,
# r'(.*)\n*=+', took any text followed by '=' -- an entry that mentioned '='
# became the version and the build failed (CR24).
_HEADING = re.compile(r'^(\S[^\n]*)\n=+[ \t]*$', re.MULTILINE)


def get_versions(base_path):
    """The CHANGELOG's headings, newest first."""
    if not os.path.exists(base_path):
        base_path = os.path.dirname(__file__)
    path = os.path.join(base_path, "CHANGELOG")
    with open(path, "rb") as f:
        text = str(f.read(), 'utf-8').strip()
    return [_h.strip() for _h in _HEADING.findall(text)]


UNRELEASED = 'Unreleased'
"""The heading the CHANGELOG collects changes under until a release names them."""


def get_latest_version(base_path=''):
    """
    The version the build takes: the CHANGELOG's first heading, skipping an
    `Unreleased` one -- the changes merged since the last release. Renaming
    that heading to vX.Y.Z is what releases them (the `version` and `tag` jobs of .github/workflows/ci.yml).
    """
    versions = [_v for _v in (get_versions(base_path) or []) if _v != UNRELEASED]
    if not versions:
        raise Exception("CHANGELOG Format Error~")
    _version = versions[0][1:] if versions[0].startswith('v') else versions[0]
    if not re.match(r'^\d+(\.\d+)*$', _version):
        raise Exception("CHANGELOG Format Error~ the first version heading is {!r}".format(versions[0]))
    return _version
