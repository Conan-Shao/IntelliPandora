"""Repositories, their files, and who may use them."""
import base64

from ipandora.core import api


class RepoApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    def _at(self, **params):
        return dict(params, base=self.base_url)

    @api.http.post('{base}/api/v1/user/repos')
    def create(self, name: str, private: bool = False, auto_init: bool = True):
        return dict(other_params=self._at(), json={'name': name, 'private': private, 'auto_init': auto_init,
                                                   'default_branch': 'main'})

    @api.http.get('{base}/api/v1/repos/{repo}')
    def get(self, repo: str):
        return dict(other_params=self._at(repo=repo))

    @api.http.delete('{base}/api/v1/repos/{repo}')
    def delete(self, repo: str):
        return dict(other_params=self._at(repo=repo))

    @api.http.put('{base}/api/v1/repos/{repo}/collaborators/{user}')
    def add_collaborator(self, repo: str, user: str, permission: str):
        return dict(other_params=self._at(repo=repo, user=user), json={'permission': permission})

    @api.http.post('{base}/api/v1/repos/{repo}/contents/{path}')
    def create_file(self, repo: str, path: str, text: str, branch: str = 'main', new_branch: str = ''):
        return dict(other_params=self._at(repo=repo, path=path),
                    json={'content': base64.b64encode(text.encode()).decode(), 'message': 'add ' + path,
                          'branch': branch, 'new_branch': new_branch or branch})

    @api.http.get('{base}/api/v1/repos/{repo}/contents/{path}')
    def get_file(self, repo: str, path: str, ref: str = 'main'):
        return dict(other_params=self._at(repo=repo, path=path), params={'ref': ref})

    @api.http.put('{base}/api/v1/user/starred/{repo}')
    def star(self, repo: str):
        return dict(other_params=self._at(repo=repo))

    @api.http.get('{base}/api/v1/repos/{repo}/stargazers')
    def stargazers(self, repo: str):
        return dict(other_params=self._at(repo=repo))
