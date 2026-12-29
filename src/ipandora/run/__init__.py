# -*- coding: utf-8 -*-
# @Author: SHAO
# @File  : cmd.py
# @Time  : 2024-04-17
from ipandora.run.watch import supervised


def _main():
    from ipandora.run.commandmanager import CommandManager
    CommandManager().parse_args()


def command_line():
    supervised(_main)
