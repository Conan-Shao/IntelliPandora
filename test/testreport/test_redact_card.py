# -*- coding: utf-8 -*-
"""
@File  : test_redact_card.py
@Time  : 2026-12-12

Payment card numbers are masked in reports to their last four digits: an
agent that read a card back to a user left it in report.html as written.
Only numbers a card scheme issues are taken -- its range, its length, its
Luhn check digit -- so order numbers, timestamps and phone numbers stay.
The numbers here are the schemes' published test numbers.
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
        ('card 4111 1111 1111 1111 ok', 'card ****1111 ok'),
        ('card 4111-1111-1111-1111', 'card ****1111'),
        ('{"pan": "378282246310005"}', '{"pan": "****0005"}'),
    ])
    def test_masked_to_the_last_four(self, text, masked):
        assert redact_text(text) == masked

    @pytest.mark.parametrize('text', [
        '订单 1734000000000 号',
        '电话 13800138000',
        'trace 12345678901234567890',
        '2026-12-12 10:00:00',
        'ref A4111111111111111',                 # part of a word
        'card 4111111111111112',                 # check digit wrong
    ])
    def test_left_alone(self, text):
        assert redact_text(text) == text

    def test_in_a_structure_and_a_body(self):
        assert redact({'reply': '卡号 4111111111111111', 'card': 4111111111111111, 'n': 1734000000000}) == \
            {'reply': '卡号 ****1111', 'card': '****1111', 'n': 1734000000000}
        assert redact_body('{"card": "5500005555555559"}') == '{"card":"****5559"}'
        # a 20-digit id kept as a number, 62...: no card is that long
        assert redact({'id': 62220202001122334455}) == {'id': 62220202001122334455}

    def test_the_mask(self):
        assert card_mask('4111111111111111') == '****1111'
