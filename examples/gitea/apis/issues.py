"""Issues and pull requests."""
from ipandora.core import api


class IssueApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    def _at(self, **params):
        return dict(params, base=self.base_url)

    @api.http.post('{base}/api/v1/repos/{repo}/issues')
    def create(self, repo: str, title: str, body: str = ''):
        return dict(other_params=self._at(repo=repo), json={'title': title, 'body': body})

    @api.http.get('{base}/api/v1/repos/{repo}/issues')
    def list(self, repo: str, state: str = 'open', limit: int = 50, page: int = 1):
        return dict(other_params=self._at(repo=repo), params={'state': state, 'limit': limit, 'page': page,
                                                              'type': 'issues'})

    @api.http.get('{base}/api/v1/repos/{repo}/issues/{number}')
    def get(self, repo: str, number: int):
        return dict(other_params=self._at(repo=repo, number=number))

    @api.http.patch('{base}/api/v1/repos/{repo}/issues/{number}')
    def edit(self, repo: str, number: int, **fields):
        return dict(other_params=self._at(repo=repo, number=number), json=fields)

    @api.http.post('{base}/api/v1/repos/{repo}/issues/{number}/comments')
    def comment(self, repo: str, number: int, body: str):
        return dict(other_params=self._at(repo=repo, number=number), json={'body': body})


class PullApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    def _at(self, **params):
        return dict(params, base=self.base_url)

    @api.http.post('{base}/api/v1/repos/{repo}/pulls')
    def create(self, repo: str, title: str, head: str, base: str = 'main'):
        return dict(other_params=self._at(repo=repo), json={'title': title, 'head': head, 'base': base})

    @api.http.get('{base}/api/v1/repos/{repo}/pulls/{number}')
    def get(self, repo: str, number: int):
        return dict(other_params=self._at(repo=repo, number=number))

    @api.http.post('{base}/api/v1/repos/{repo}/pulls/{number}/merge')
    def merge(self, repo: str, number: int):
        return dict(other_params=self._at(repo=repo, number=number), json={'Do': 'merge'})
