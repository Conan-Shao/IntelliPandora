import pytest

from ipandora.core.assertion import assert_all, that


def test_skips():
    pytest.skip('no data in this environment')


@pytest.mark.parametrize('n', [1, 2])
def test_param(n):
    assert_all(that(n, 'n') > 0)


def test_dropped():
    x = 1
