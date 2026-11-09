# -*- coding: utf-8 -*-
# @Author: Shao Feng
# @File  : __init__.py.py
# @Time  : 2024-04-17
from ipandora.core.protocol import Api
from ipandora.utils.log import logger
api = Api()


__all__ = ['api', 'logger']
