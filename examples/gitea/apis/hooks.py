"""Webhooks: what Gitea tells other systems."""
from ipandora.core import api


class HookApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    @api.http.post('{base}/api/v1/repos/{repo}/hooks')
    def create(self, repo: str, url: str, events=('issues',)):
        return dict(other_params={'base': self.base_url, 'repo': repo},
                    json={'type': 'gitea', 'active': True, 'events': list(events),
                          'config': {'url': url, 'content_type': 'json'}})
