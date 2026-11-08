# -*- coding: utf-8 -*-
# @Author: Shao Feng
# @File  : version.py
# @Time  : 2024-04-17
import re
import os


def get_versions(base_path):
    if not os.path.exists(base_path):
        base_path = os.path.dirname(__file__)
    path = os.path.join(base_path, "CHANGELOG")
    with open(path, "rb+") as f:
        text = str(f.read(), 'utf-8').strip()
    result = re.findall(re.compile(r'(.*)\n*=+'), text)
    return result


UNRELEASED = 'Unreleased'
"""The heading the CHANGELOG collects changes under until a release names them."""


def get_latest_version(base_path=''):
    """
    The version the build takes: the CHANGELOG's first heading, skipping an
    `Unreleased` one -- the changes merged since the last release. Renaming
    that heading to vX.Y.Z is what releases them (.github/workflows/tag.yml).
    """
    versions = [_v for _v in (get_versions(base_path) or []) if _v.strip() != UNRELEASED]
    if not versions:
        raise Exception("CHANGELOG Format Error~")
    return str(versions[0]).replace('v', '')
