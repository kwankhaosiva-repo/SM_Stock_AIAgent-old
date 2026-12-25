import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from analysis.investment_framework import (
    compute_risk_plan,
    detect_asset_class,
    get_framework_spec,
    resolve_horizon,
)
from reporting.line_report_renderer import LineReportRenderer


class InvestmentFrameworkTests(unittest.TestCase):
    def test_detect_asset_class_covers_all_supported_markets(self):
        self.assertEqual(detect_asset_class('AAPL'), 'stock')
        self.assertEqual(detect_asset_class('PTT.BK'), 'stock')
        self.assertEqual(detect_asset_class('GC=F'), 'gold')
        self.assertEqual(detect_asset_class('XAUUSD=X'), 'gold')
        self.assertEqual(detect_asset_class('USDTHB=X'), 'forex')
        self.assertEqual(detect_asset_class('USDJPY'), 'forex')
        self.assertEqual(detect_asset_class('BTC-USD'), 'btc')
        self.assertEqual(detect_asset_class('IBIT'), 'btc')
        self.assertEqual(detect_asset_class('ETH-USD'), 'altcoin')
        self.assertEqual(detect_asset_class('SOL-USD'), 'altcoin')

    def test_resolve_horizon_and_framework_spec(self):
        self.assertEqual(resolve_horizon({'investment_goal': 'Long'}), 'long_term')
        self.assertEqual(resolve_horizon({'investment_goal': 'Short'}), 'short_term')
        self.assertEqual(resolve_horizon({'core_strategy': 'Technical'}), 'short_term')
        self.assertEqual(resolve_horizon({'core_strategy': 'Value'}), 'long_term')
        self.assertEqual(resolve_horizon({'investment_goal': 'Medium'}), 'balanced')

        gold_spec = get_framework_spec('GC=F', {'investment_goal': 'Short'})
        self.assertEqual(gold_spec['asset_class'], 'gold')
        self.assertIn('ดอกเบี้ยสหรัฐ', gold_spec['core_question'])

        stock_long = get_framework_spec('GOOG', {'investment_goal': 'Long'})
        self.assertEqual(stock_long['asset_class'], 'stock')
        self.assertEqual(stock_long['horizon'], 'long_term')
        self.assertTrue(len(stock_long['focus_pillars']) >= 4)

    def test_compute_risk_plan_position_sizing_exact_math(self):
        # Entry 10.0, Support 9.5 -> risk_per_unit = 0.5, Target 11.0 -> R:R = 2.0
        # Budget 100,000 with 1.0% risk = 1,000 max loss -> 1,000 / 0.5 = 2,000 units
        plan = compute_risk_plan(
            price=10.0,
            technicals={'support': '9.50', 'resistance': '11.00'},
            profile={'portfolio_budget': 100000, 'risk_per_trade_pct': 1.0},
        )
        self.assertTrue(plan['available'])
        self.assertEqual(plan['entry'], 10.0)
        self.assertEqual(plan['stop_loss'], 9.5)
        self.assertEqual(plan['take_profit'], 11.0)
        self.assertEqual(plan['rr_ratio'], 2.0)
        self.assertEqual(plan['max_loss_amount'], 1000.0)
        self.assertEqual(plan['max_units'], 2000)

    def test_market_brief_card_renders_risk_plan_and_zero_decorative_button_emojis(self):
        risk_plan = compute_risk_plan(
            price=200.0,
            technicals={'support': '190.0', 'resistance': '220.0'},
            profile={'portfolio_budget': 100000, 'risk_per_trade_pct': 1.5},
        )
        brief = {
            'symbol': 'GOOG',
            'impact': 'Positive',
            'summary': 'ธุรกิจโฆษณาและคลาวด์เติบโตต่อเนื่อง',
            'news_flash': ['รายได้คลาวด์โตเกินคาด'],
            'reasons': {'news': ['ข่าวบวก'], 'financials': ['P/E เหมาะสม'], 'stats': ['RSI 55']},
            'advice': ['ทยอยสะสมใกล้แนวรับ 190'],
            'asset_label': 'หุ้น',
            'horizon_label': 'ลงทุนระยะยาว',
            'risk_plan': risk_plan,
        }
        bubble = LineReportRenderer.render_market_brief_card('GOOG', brief)
        serialized = json.dumps(bubble, ensure_ascii=False)

        self.assertIn('หุ้น · ลงทุนระยะยาว', serialized)
        self.assertIn('ราคาล่าสุด', serialized)
        self.assertIn('จุดตัดขาดทุน', serialized)
        self.assertIn('190.00', serialized)
        self.assertIn('220.00', serialized)
        self.assertIn('R:R 1:2.00', serialized)
        self.assertIn('สูงสุด 150 หน่วย', serialized)
        self.assertNotIn('• Negative —', serialized)
        # Anti-slop UI check: no decorative button emojis
        for emoji in ('📊', '📰', '📋'):
            self.assertNotIn(emoji, serialized)

    def test_forex_4_decimal_precision_and_btc_fractional_sizing(self):
        # Forex: 4 decimal precision preserved
        fx_plan = compute_risk_plan(
            price=1.0842,
            technicals={'support': '1.0642', 'resistance': '1.1242'},
            profile={'portfolio_budget': 100000, 'risk_per_trade_pct': 1.0},
            asset_class='forex',
        )
        self.assertEqual(fx_plan['decimals'], 4)
        self.assertEqual(fx_plan['entry_display'], '1.0842')
        self.assertEqual(fx_plan['stop_loss_display'], '1.0642')
        self.assertEqual(fx_plan['take_profit_display'], '1.1242')
        self.assertEqual(fx_plan['rr_ratio'], 2.0)

        # BTC: fractional units allowed so high price does not round down to 0
        btc_plan = compute_risk_plan(
            price=95000.0,
            technicals={'support': '90000.0', 'resistance': '105000.0'},
            profile={'portfolio_budget': 100000, 'risk_per_trade_pct': 1.5},
            asset_class='btc',
        )
        self.assertGreater(btc_plan['max_units'], 0)
        self.assertEqual(btc_plan['max_units'], 0.3)

    def test_news_ranking_company_beats_macro_for_stocks_and_macro_boosted_for_gold(self):
        from analysis.news_cleaning import clean_and_rank

        items = [
            {
                'title': '[MACRO] ดอกเบี้ยสหรัฐทรงตัว',
                'source_type': 'macro_news',
                'published_at': '2026-12-23 10:00',
            },
            {
                'title': 'บริษัทประกาศปันผลพิเศษ',
                'source_type': 'company_news',
                'published_at': '2026-12-23 10:00',
            },
        ]
        # For stocks: company_news beats macro_news
        stock_ranked = clean_and_rank(items, max_items=5, asset_class='stock')
        self.assertEqual(stock_ranked[0]['source_type'], 'company_news')

        # For gold: macro news gets boosted (+1) and leads
        gold_ranked = clean_and_rank(items, max_items=5, asset_class='gold')
        self.assertEqual(gold_ranked[0]['source_type'], 'macro_news')

    def test_daily_news_query_and_indicator_volume_ratio(self):
        from global_stock_helper import _build_news_search_query
        from analysis.indicators import calculate_indicators

        self.assertIn('ราคาทองคำ', _build_news_search_query('GC=F'))
        self.assertNotIn('หุ้น', _build_news_search_query('GC=F'))
        self.assertIn('Bitcoin', _build_news_search_query('BTC-USD'))
        self.assertIn('when:3d', _build_news_search_query('USDTHB=X'))
        self.assertIn('when:7d', _build_news_search_query('GOOG'))

        # RVOL check: 19 days of 1000 + latest day of 2000 -> avg20 = 1050 -> 2000/1050 = 1.90x
        prices = [1.05 + i * 0.001 for i in range(25)]
        volumes = [1000.0] * 24 + [2000.0]
        ind = calculate_indicators(prices, volumes)
        self.assertEqual(ind['volume_ratio'], '1.90x')
        self.assertEqual(len(ind['support'].split('.')[1]), 4)  # 4 decimals for < 2.0 price


if __name__ == '__main__':
    unittest.main()
