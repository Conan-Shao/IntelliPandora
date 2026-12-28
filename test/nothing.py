# -*- coding: utf-8 -*-
"""The mark of a test that says what a judgement is when there is nothing to judge (scripts/check_judgements.py)."""


def nothing_to_judge(*judgements: str):
    """`judgements`: `module:function` or `module:Class.method`, each as a string literal -- the gate reads the source."""
    if not judgements or not all(':' in _j for _j in judgements):
        raise ValueError('nothing_to_judge() names the judgements it is about, as "ipandora.core.cli:exit_is"')
    return lambda test: test
