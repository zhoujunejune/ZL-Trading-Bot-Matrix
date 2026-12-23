"""Regression checks for the live dashboard's AI validation panel."""
import unittest

import live_dashboard


class LiveDashboardAIValidationTests(unittest.TestCase):
    def test_page_exposes_both_forward_validation_horizons(self):
        page = live_dashboard.PAGE
        self.assertIn('id="ai-validation-metrics"', page)
        self.assertIn('d.validationByHorizon', page)
        self.assertIn('["15m","60m"]', page)
        self.assertIn("原始候选信号", page)
        self.assertIn("AI 可执行决策（BUY / SELL）", page)

    def test_panel_does_not_present_forward_metrics_as_trade_profit(self):
        page = live_dashboard.PAGE
        self.assertIn("不是实际成交盈亏", page)
        self.assertIn("不代表真实交易胜率", page)
        self.assertIn("样本量偏少（不足30）", page)


if __name__ == "__main__":
    unittest.main()
