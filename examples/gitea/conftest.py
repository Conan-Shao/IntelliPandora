"""Who can log in to Gitea, and how."""
import secrets

from apis.users import TokenApi
from ipandora.core import auth

GITEA = {}
"""Where Gitea is, once tests/conftest.py has started it: {'url': ...}."""
PASSWORDS = {}
"""Of this run's users: made up when the run starts, and gone with it."""


class GiteaLogin(auth.Provider):
    login_url = r'/user/login'

    def login(self, name, session):
        r = TokenApi(GITEA['url']).create(name, PASSWORDS[name], 'tests-' + secrets.token_hex(4))
        if r.status_code != 201:
            raise RuntimeError('making a token returned {}: {}'.format(r.status_code, r.text))
        return auth.Bearer(r.json()['sha1'])

    def web_login(self, name, page):
        page.goto(GITEA['url'] + '/user/login')
        page.get_by_label('Username or Email Address').fill(name)
        page.get_by_label('Password').fill(PASSWORDS[name])
        page.get_by_role('button', name='Sign In').click()
        page.wait_for_url(lambda url: '/user/login' not in url)


auth.provider(GiteaLogin())
