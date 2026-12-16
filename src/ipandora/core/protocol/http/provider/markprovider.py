# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : markprovider.py
@Time  : 2024-04-19
"""
from ipandora.core.base.data.markdata import MarkData


class Mark(object):
    mark_key = '__pandora_mark__'

    mark_not_null_keys = ['module']

    # Taken by the first version of the framework and read by nothing since:
    # request encryption and Locust's catch_response went with it (CR25).
    # Deprecated in v1.12.0, removed (CR68): a value is an error; the empty
    # defaults, which never warned, are still dropped.
    REMOVED = ('encrypt', 'catch_response', 'proto_handle')

    def __init__(self, module: str = '', no_log: bool = False, **kwargs):
        """
        :param module: which entry of the endpoints this API's address comes from
        :param no_log: leave this API's calls out of the request log
        """
        _given = sorted(_k for _k in self.REMOVED if kwargs.pop(_k, None) not in (None, '', False))
        if _given:
            raise TypeError('api.mark({}): removed -- it never did anything; deprecated since v1.12.0 (CR25)'.format(
                ', '.join('{}=...'.format(_k) for _k in _given)))
        self._func = ''
        self._module = module
        self._keyword = {**kwargs, 'module': module, 'no_log': no_log}

    @property
    def keyword(self):
        for _key in self.mark_not_null_keys:
            if _key not in self._keyword or not self._keyword.get(_key):
                raise ValueError('must give a [{0}] value in @api.mark('
                                 '{0}=\'{{here need a value}}\') '.format(_key))

        return self._keyword

    def __call__(self, f):
        self._func = f
        setattr(f, self.mark_key, MarkData(keywords=self.keyword))
        return f
