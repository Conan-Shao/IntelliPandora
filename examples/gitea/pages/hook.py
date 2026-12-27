"""A webhook's settings page: what became of each delivery. Gitea has no API for it."""


class HookPage:

    def __init__(self, page):
        self.page = page

    def open(self, repo: str, hook: int) -> 'HookPage':
        self.page.goto('/{}/settings/hooks/{}'.format(repo, hook))
        return self

    def answers(self) -> list:
        """What the receiver answered to each delivery, the latest first: '200', '0' when no answer came, '-' not sent yet."""
        self.page.reload()
        # the tabs of a delivery are there but hidden until it is opened, so by attribute and not by role
        return [t.split()[-1] for t in self.page.locator('a[data-tab^="response-"]').all_text_contents()]
