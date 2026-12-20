"""Offline unit tests for 0 ms business-critical caption mismatch verification."""
import unittest

from duologue.verify import check_critical_mismatch, format_mismatch_badge


class VerifyTests(unittest.TestCase):
    def test_catches_magnitude_and_number_errors(self):
        self.assertIn('数字', check_critical_mismatch(
            'me', '我们的起订量是500件。', 'Our MOQ is 5,000 units.'))
        self.assertIn('数字', check_critical_mismatch(
            'me', '单价是12.5美元。', 'The unit price is $125.'))
        self.assertIn('数字', check_critical_mismatch(
            'them', 'We need delivery within 14 days.', '我们需要在40天内交货。'))
        self.assertIn('数字', check_critical_mismatch(
            'me', '预算是三万五。', 'The budget is 3,500.'))

    def test_accepts_equivalent_zh_en_numbers_and_formats(self):
        self.assertEqual([], check_critical_mismatch(
            'me', '我们的起订量是五百件，单价十二点五美元。',
            'Our MOQ is 500 units and the unit price is $12.50.'))
        self.assertEqual([], check_critical_mismatch(
            'me', '首批出货一万五千件。', 'The first batch ships 15k units.'))
        self.assertEqual([], check_critical_mismatch(
            'me', '周二下午三点半开会，12月15日交付。',
            'Meet on Tuesday at 3:30 PM, deliver on December 15th.'))
        self.assertEqual([], check_critical_mismatch(
            'them', 'This is a B2B Q3 plan for one moment.',
            '这是一个 B2B Q3 计划，请稍等一下。'))

    def test_catches_currency_flips_and_drops(self):
        self.assertIn('币种', check_critical_mismatch(
            'me', '单价是12.5美元。', 'The unit price is 12.5 RMB.'))
        self.assertIn('币种', check_critical_mismatch(
            'me', '总价5000元人民币。', 'The total price is $5,000.'))
        self.assertIn('币种', check_critical_mismatch(
            'them', 'The quote is 200 euros.', '报价是200美元。'))
        self.assertEqual([], check_critical_mismatch(
            'me', '报价是100港币。', 'The quote is HK$100.'))
        self.assertEqual([], check_critical_mismatch(
            'me', '单价12.5美元。', 'The unit price is $12.50.'))

    def test_catches_percentage_errors_without_discount_false_positive(self):
        self.assertIn('百分比', check_critical_mismatch(
            'me', '定金比例是30%。', 'The deposit ratio is 13 percent.'))
        self.assertIn('百分比', check_critical_mismatch(
            'me', '毛利率提升百分之十五。', 'Gross margin improved significantly.'))
        self.assertEqual([], check_critical_mismatch(
            'me', '定金是百分之三十。', 'The deposit is 30%.'))
        # Chinese "八折" idiom naturally translates to "20% off" -> no false alarm.
        self.assertEqual([], check_critical_mismatch(
            'me', '老客户可以打八折。', 'Returning customers get 20% off.'))

    def test_catches_negation_flips_without_phatic_false_positives(self):
        self.assertEqual(['否定'], check_critical_mismatch(
            'me', '这个报价不含运费。', 'This quote includes shipping.'))
        self.assertEqual(['否定'], check_critical_mismatch(
            'me', '我们的起订量是500件，不是5000件。', 'Our MOQ is 500 units and 5,000 units.'))
        self.assertEqual(['否定'], check_critical_mismatch(
            'them', 'We cannot accept this delivery date.', '我们可以接受这个交付日期。'))
        # Equivalent negative wording must NOT false-alarm.
        self.assertEqual([], check_critical_mismatch(
            'me', '这个报价不含运费。', 'Shipping is excluded from this quote.'))
        self.assertEqual([], check_critical_mismatch(
            'me', '这个方案不支持退款。', 'This plan is non-refundable.'))
        # Polite phatic idioms must NOT false-alarm.
        self.assertEqual([], check_critical_mismatch(
            'me', '没问题，我们马上安排。', 'Sounds good, we will arrange it right away.'))
        self.assertEqual([], check_critical_mismatch(
            'them', 'No worries, let us move on.', '好的，我们继续下一项。'))

    def test_format_badge_and_empty_inputs(self):
        self.assertEqual([], check_critical_mismatch('me', '', 'Hello'))
        self.assertEqual([], check_critical_mismatch('me', '你好', ''))
        self.assertEqual(format_mismatch_badge(['数字', '币种']), '核对：数字/币种')
        self.assertEqual(format_mismatch_badge([]), '')


if __name__ == '__main__':
    unittest.main()
