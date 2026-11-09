# -*- coding: utf-8 -*-
"""
@Author: Shao Feng
@File  : markprovider.py
@Time  : 2024-04-19
"""
import warnings

from ipandora.core.base.data.markdata import MarkData


class Mark(object):
    mark_key = '__pandora_mark__'

    mark_not_null_keys = ['module']

    # Taken by the first version of the framework and read by nothing since:
    # request encryption and Locust's catch_response went with it (CR25).
    # Still accepted, with a warning, so a suite that passes them keeps running.
    DEPRECATED = ('encrypt', 'catch_response', 'proto_handle')

    def __init__(self, module: str = '', no_log: bool = False, **kwargs):
        """
        :param module: which entry of the endpoints this API's address comes from
        :param no_log: leave this API's calls out of the request log
        """
        _ignored = sorted(_k for _k in self.DEPRECATED if kwargs.pop(_k, None) not in (None, '', False))
        if _ignored:
            warnings.warn('api.mark({}) does nothing and will be removed in the next minor version'.format(
                ', '.join('{}=...'.format(_k) for _k in _ignored)), DeprecationWarning, stacklevel=2)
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
