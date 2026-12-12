# -*- coding: utf-8 -*-
"""
@File  : test_redact_card.py
@Time  : 2026-12-12

Payment card numbers are masked in reports to their last four digits: an
agent that read a card back to a user left it in report.html as written.
Only numbers a card scheme issues are taken -- its range, its length, its
Luhn check digit -- so order numbers, timestamps and phone numbers stay.
The schemes' published test numbers are cards, but are never masked (CR56):
the masking tests use numbers made up in each range, with a valid check digit.
"""
import pytest

from ipandora.core.report.redact import card_mask, is_card, redact, redact_body, redact_text


class TestWhatIsACard:

    @pytest.mark.parametrize('number', [
        '4111111111111111',          # Visa
        '4222222222222',             # Visa, 13 digits
        '5500005555555559',          # Mastercard
        '2223000048400011',          # Mastercard, 2-series
        '378282246310005',           # American Express
        '30569309025904',            # Diners
        '6011111111111117',          # Discover
        '3530111333300000',          # JCB
        '6222020200112233',          # UnionPay: no Luhn check digit, as some are not issued with one
    ])
    def test_a_card(self, number):
        assert is_card(number)

    @pytest.mark.parametrize('number', [
        '4111111111111112',          # Visa range, wrong check digit
        '5500005555555550',
        '1734000000000',             # a millisecond timestamp
        '1234567890123456',          # an order number: no scheme issues from 1
        '9999999999999995',          # passes Luhn, no scheme
        '622202020011',              # too short, even for UnionPay
        '41111111111111111111',      # too long
        '62220202001122334455',      # too long for UnionPay too, though it needs no check digit
    ])
    def test_not_a_card(self, number):
        assert not is_card(number)


class TestInText:

    @pytest.mark.parametrize('text,masked', [
        ('款项将退回卡号 6222020200112233。', '款项将退回卡号 ****2233。'),
        ('退回卡号6222020200112233。', '退回卡号****2233。'),        # right after Chinese characters
        ('card 4532 0151 1283 0366 ok', 'card ****0366 ok'),
        ('card 4532-0151-1283-0366', 'card ****0366'),
        ('{"pan": "378282246312340"}', '{"pan": "****2340"}'),
    ])
    def test_masked_to_the_last_four(self, text, masked):
        assert redact_text(text) == masked

    @pytest.mark.parametrize('text', [
        '订单 1734000000000 号',
        '电话 13800138000',
        'trace 12345678901234567890',
        '2026-12-12 10:00:00',
        'ref A4111111111111111',                 # part of a word
        'card 4532015112830367',                 # check digit wrong
    ])
    def test_left_alone(self, text):
        assert redact_text(text) == text

    def test_in_a_structure_and_a_body(self):
        assert redact({'reply': '卡号 4532015112830366', 'card': 4532015112830366, 'n': 1734000000000}) == \
            {'reply': '卡号 ****0366', 'card': '****0366', 'n': 1734000000000}
        assert redact_body('{"card": "5529837264910270"}') == '{"card":"****0270"}'
        # a 20-digit id kept as a number, 62...: no card is that long
        assert redact({'id': 62220202001122334455}) == {'id': 62220202001122334455}

    def test_the_mask(self):
        assert card_mask('4111111111111111') == '****1111'


class TestWhatCR56Found:

    @pytest.mark.parametrize('number', ['4242424242424242', '4111111111111111', '5555555555554444',
                                        '378282246310005', '6200000000000005'])
    def test_a_published_test_card_is_left_as_it_is(self, number):
        # a payment test's evidence: masked, nobody could tell which test card the API sent back
        _evidence = "data.card == '{}'".format(number)
        assert is_card(number) and redact_text(_evidence) == _evidence
        assert redact({'card': int(number)}) == {'card': int(number)}

    @pytest.mark.parametrize('number', ['4532015112830366', '5529837264910270', '2720001234567892',
                                        '378282246312340', '30569312345679', '6011445566778891',
                                        '3530111122223330'])
    def test_any_other_card_is_masked(self, number):
        assert redact_text('card {}'.format(number)) == 'card ****{}'.format(number[-4:])

    @pytest.mark.parametrize('key', ['cvc', 'cvv', 'CVV2', 'cvc2', 'cvn', 'card_code', 'securityCode',
                                     'security_code'])
    def test_the_security_code_beside_it(self, key):
        # the number was masked and the code beside it published
        assert redact({key: '123'}) == {key: '***REDACTED***'}
        assert '123' not in redact_text("{{'{}': '123'}}".format(key))
