"""Users and their access tokens."""
import base64

from ipandora.core import api


class TokenApi:
    """Used by the login provider in conftest.py: the one call that takes a password."""

    def __init__(self, base_url: str):
        self.base_url = base_url

    @api.http.post('{base}/api/v1/users/{user}/tokens')
    def create(self, user: str, password: str, name: str):
        basic = base64.b64encode('{}:{}'.format(user, password).encode()).decode()
        return dict(other_params={'base': self.base_url, 'user': user}, headers={'Authorization': 'Basic ' + basic},
                    json={'name': name, 'scopes': ['all']})


class UserApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    @api.http.post('{base}/api/v1/admin/users')
    def create(self, username: str, password: str):
        return dict(other_params={'base': self.base_url},
                    json={'username': username, 'password': password, 'email': username + '@example.com',
                          'must_change_password': False})

    @api.http.get('{base}/api/v1/user')
    def me(self):
        return dict(other_params={'base': self.base_url})
