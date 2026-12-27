# -*- coding: utf-8 -*-
"""
old-v*/ holds what a release wrote (test_old_data.py), its test files among
them: a suite made to fail in places, run by that test in a project of its
own, never collected here. project-v*/ is a whole project a release made
(test/testinstall/test_upgrade.py).
"""
collect_ignore_glob = ['old-v*', 'project-v*']
