from ipandora.core.assertion import assert_all, that


def test_stable():
    assert_all(that(1, 'one') == 1)


def test_breaks():
    v = 3
    assert_all(that(v, 'v') == 2)


def test_recovers():
    v = 1
    assert_all(that(v, 'v') == 1)


def test_loosened():
    assert_all(that(5, 'limit') <= 10)


def test_always_fails():
    total = 1
    assert total == 2


def test_signed_in():
    # the expected value carries a password: v1.13.0 kept it in the baseline as written,
    # later versions mask it, and must read the old baseline masked too (CR31)
    url = 'https://tester:not-a-real-password@shop.example/api'
    assert_all(that(url, 'url') == 'https://tester:not-a-real-password@shop.example/api')
