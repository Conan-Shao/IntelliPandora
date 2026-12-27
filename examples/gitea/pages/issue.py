"""An issue: making one, and what can be done on its page."""
import re


class NewIssuePage:

    def __init__(self, page):
        self.page = page

    def open(self, repo: str) -> 'NewIssuePage':
        self.page.goto('/{}/issues/new'.format(repo))
        return self

    def submit(self, title: str, comment: str = '') -> 'IssuePage':
        self.page.get_by_role('textbox', name='Title').fill(title)
        self.page.get_by_role('textbox', name='Leave a comment').fill(comment)
        self.page.get_by_role('button', name='Create Issue').click()
        self.page.wait_for_url(re.compile(r'/issues/\d+$'))
        return IssuePage(self.page)


class IssuePage:

    def __init__(self, page):
        self.page = page

    def open(self, repo: str, number: int) -> 'IssuePage':
        self.page.goto('/{}/issues/{}'.format(repo, number))
        return self

    @property
    def title(self):
        return self.page.get_by_role('heading', level=1)

    @property
    def close_button(self):
        return self.page.get_by_role('button', name='Close Issue')

    @property
    def reopen_button(self):
        return self.page.get_by_role('button', name='Reopen')
