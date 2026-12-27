class PullPage:

    def __init__(self, page):
        self.page = page

    def open(self, repo: str, number: int) -> 'PullPage':
        self.page.goto('/{}/pulls/{}'.format(repo, number))
        return self

    def merge(self) -> 'PullPage':
        # the first button opens the form with the commit message; the one in the form merges
        button = self.page.get_by_role('button', name='Create merge commit')
        button.click()
        self.page.get_by_role('button', name='Cancel').wait_for()
        button.click()
        return self

    @property
    def merged(self):
        return self.page.get_by_text('Pull request successfully merged and closed')
