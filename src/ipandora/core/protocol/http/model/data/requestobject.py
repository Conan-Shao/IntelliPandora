# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : requestobject.py
@Time  : 2024-04-19
"""
from requests.structures import CaseInsensitiveDict
from ipandora.core.protocol.http.model.data.baseobject import BaseObject
from ipandora.core.schedule.runtime import Runtime
from ipandora.core.schedule.session import SessionManager


class RequestObject(BaseObject):

    def _init(self):
        self.handleAuth()
        self.handleHeaders()
        self.handleUrl()
        self.handleTimeout()

    @property
    def url(self):
        return self.args[0] if self.args else self.option.host

    @url.setter
    def url(self, url):
        _l = list(self.args)
        _l[0] = url
        self._args = tuple(_l)

    @property
    def headers(self):
        return self._headers or self.kwargs.get('headers', {})

    @headers.setter
    def headers(self, headers: dict = None):
        self._headers.update(headers)
        self._kwargs.update(
            {'headers': {**headers, **self._kwargs.get('headers', {})}})

    def handleAuth(self):

        # merge option auth
        if self._option.auth and 'auth' not in self.kwargs:
            self.kwargs.update({'auth': self._option.auth})

    def handleHeaders(self):
        _h_n = CaseInsensitiveDict()
        _r_h = self.kwargs.get('headers', {})
        # what the case itself put on this request, before anything is merged
        # in: a credential written here is the case's own and is never
        # replaced or refreshed (core/auth.apply)
        self.explicit_headers = dict(_r_h) if isinstance(_r_h, dict) else {}

        _h_n.update(self.option.header)
        if isinstance(_r_h, dict):
            _h_n.update(_r_h)

        # file request don't need content-type
        if 'files' in self.kwargs and self.kwargs.get('files'):
            pass
        elif 'Content-Type' not in _h_n:
            # `data=` a mapping, or pairs, is a form, and requests sends it as one: calling it JSON made a login
            # form arrive empty. Text and bytes keep the default: they are how a JSON body is sent by hand
            _form = self.kwargs.get('data')
            if self.kwargs.get('json') is not None or not (_form and isinstance(_form, (dict, list, tuple))):
                _h_n.update({"Content-type": "application/json"})
            # The session's headers fill in, they do not override: merged on
            # top, requests' defaults (Accept */*, User-Agent) replaced what
            # the case asked for -- Accept: text/csv went out as */*.
            for _k, _v in SessionManager.getHeaders().items():
                if _k not in _h_n:
                    _h_n[_k] = _v

        self._headers = _h_n
        self.kwargs.update({"headers": _h_n})

    def handleUrl(self):
        if not self._option.host:
            return
        _r_u = str(self.args[0]).strip('/') if self.args else ''

        if '.' not in _r_u and '.' in self._option.host:
            self.url = '/'.join((self._option.host, _r_u))

    def handleTimeout(self):
        if self._option.timeout and 'timeout' not in self.kwargs:
            self.kwargs.update({'timeout': self._option.timeout})
