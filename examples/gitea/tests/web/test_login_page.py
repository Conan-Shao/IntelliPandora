from playwright.sync_api import expect


def test_a_wrong_password_does_not_get_in(page):
    """口令不对时停在登录页，并说明原因"""
    page.goto('/user/login')
    page.get_by_role('textbox', name='Username or Email Address').fill('alice')
    page.get_by_role('textbox', name='Password').fill('not-the-password')
    page.get_by_role('button', name='Sign In').click()
    expect(page.get_by_text('Username or password is incorrect.')).to_be_visible()
    expect(page).to_have_url('/user/login')


def test_a_private_page_asks_a_visitor_to_log_in(page):
    """未登录打开设置页，先去登录"""
    page.goto('/user/settings')
    expect(page.get_by_role('button', name='Sign In')).to_be_visible()
