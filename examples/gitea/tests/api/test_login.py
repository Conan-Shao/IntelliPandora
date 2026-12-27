from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, status_is


def test_a_token_belongs_to_the_user_who_made_it(users):
    """用令牌访问时，身份是创建令牌的人"""
    with auth.identity('alice'):
        r = users.me()
    assert_all(status_is(r, 200), field(r, 'login') == 'alice', field(r, 'is_admin') == False)   # noqa: E712


def test_without_logging_in_there_is_no_user(users):
    """未登录时取不到当前用户"""
    with auth.identity('anonymous'):
        r = users.me()
    assert_all(status_is(r, 401))


def test_only_an_administrator_makes_users(users):
    """普通用户不能创建用户"""
    with auth.identity('alice'):
        r = users.create('mallory', 'does-not-matter-1')
    assert_all(status_is(r, 403))
