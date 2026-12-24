import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import store
from data.providers.crypto_metrics_provider import (
    format_crypto_context,
    get_crypto_metrics,
)
from data.providers.fred_macro_provider import (
    format_macro_context,
    get_macro_snapshot,
)


class MacroCryptoProviderTests(unittest.TestCase):
    def setUp(self):
        store.backend = store.MemoryBackend()

    def tearDown(self):
        store.backend = store.MemoryBackend()

    @patch('data.providers.fred_macro_provider.requests.get')
    @patch('data.providers.fred_macro_provider.Config')
    def test_fred_macro_snapshot_fetches_and_caches_24h(self, mock_cfg, mock_get):
        mock_cfg.FRED_API_KEY = 'test-fred-key'
        mock_cfg.FRED_CACHE_HOURS = 24

        def fake_get(url, params=None, timeout=10):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            sid = params['series_id']
            if sid == 'DFII10':
                resp.json.return_value = {
                    'observations': [
                        {'date': '2026-12-23', 'value': '.'},
                        {'date': '2026-12-22', 'value': '2.10'},
                        {'date': '2026-12-21', 'value': '2.05'},
                    ]
                }
            else:
                resp.json.return_value = {
                    'observations': [
                        {'date': '2026-12-22', 'value': '126.50'},
                        {'date': '2026-12-21', 'value': '126.20'},
                    ]
                }
            return resp

        mock_get.side_effect = fake_get

        first = get_macro_snapshot()
        self.assertEqual(first['real_yield_10y']['value'], 2.10)
        self.assertEqual(first['real_yield_10y']['change'], 0.05)
        self.assertEqual(first['usd_broad_index']['value'], 126.50)
        self.assertEqual(mock_get.call_count, 2)

        # Second call must come from global cache (0 extra HTTP requests)
        second = get_macro_snapshot()
        self.assertEqual(second['real_yield_10y']['value'], 2.10)
        self.assertEqual(mock_get.call_count, 2)

        ctx = format_macro_context(second)
        self.assertIn('2.10%', ctx)
        self.assertIn('DFII10', ctx)
        self.assertIn('126.50', ctx)

    @patch('data.providers.crypto_metrics_provider.requests.get')
    @patch('data.providers.crypto_metrics_provider.Config')
    def test_crypto_metrics_combines_coingecko_and_defillama_with_cache(self, mock_cfg, mock_get):
        mock_cfg.COINGECKO_API_KEY = 'test-cg-key'
        mock_cfg.CRYPTO_CACHE_HOURS = 6

        def fake_get(url, params=None, headers=None, timeout=10):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            if 'coingecko.com' in url:
                self.assertEqual(headers.get('x-cg-demo-api-key'), 'test-cg-key')
                resp.json.return_value = [
                    {
                        'market_cap': 400_000_000_000,
                        'fully_diluted_valuation': 400_000_000_000,
                        'circulating_supply': 120_000_000,
                        'total_supply': 120_000_000,
                        'max_supply': None,
                    }
                ]
            else:
                resp.json.return_value = [
                    {'name': 'Ethereum', 'tvl': 65_000_000_000},
                    {'name': 'Solana', 'tvl': 8_000_000_000},
                ]
            return resp

        mock_get.side_effect = fake_get

        first = get_crypto_metrics('ETH-USD')
        self.assertEqual(first['market_cap_usd'], 400_000_000_000)
        self.assertEqual(first['fdv_to_mcap'], 1.0)
        self.assertEqual(first['chain_tvl_usd'], 65_000_000_000)
        self.assertEqual(mock_get.call_count, 2)

        # Cached call hits zero external endpoints
        second = get_crypto_metrics('ETH-USD')
        self.assertEqual(second['chain_tvl_usd'], 65_000_000_000)
        self.assertEqual(mock_get.call_count, 2)

        ctx = format_crypto_context(second)
        self.assertIn('Market Cap $400.00B', ctx)
        self.assertIn('FDV/MCap 1.00x', ctx)
        self.assertIn('TVL (Ethereum) $65.00B', ctx)

    @patch('data.providers.finnhub_news_provider.requests.get')
    @patch('data.providers.finnhub_news_provider.Config')
    def test_finnhub_news_uses_2h_global_cache(self, mock_cfg, mock_get):
        from data.providers.finnhub_news_provider import FinnhubNewsProvider

        mock_cfg.FINNHUB_API_KEY = 'test-fh-key'
        mock_cfg.FINNHUB_NEWS_CACHE_HOURS = 2

        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        resp.json.return_value = [
            {'headline': 'Apple beats earnings estimates', 'url': 'https://example.com/1', 'datetime': 1766500000}
        ]
        mock_get.return_value = resp

        provider = FinnhubNewsProvider()
        first = provider.fetch_news('AAPL')
        second = provider.fetch_news('AAPL')

        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(mock_get.call_count, 1)

        # Ensure every cache key is Firestore-safe (never matches reserved ^__.*__$)
        for key in store.backend.financials.keys():
            self.assertFalse(
                key.startswith('__') and key.endswith('__'),
                f'Firestore reserves __.*__ document IDs: {key}',
            )

    def test_news_cleaning_iso_timestamp_and_ascii_word_boundaries(self):
        from analysis.news_cleaning import _parse_pub_ts, impact_score

        # ISO-8601 Z timestamp parses cleanly
        ts = _parse_pub_ts('2026-12-24T10:30:00Z')
        self.assertGreater(ts, 0)

        # Word boundaries prevent false positives on 'forward', 'sector', 'offered'
        self.assertEqual(impact_score('Tech sector offered forward guidance update', 'stock'), 5)  # only 'guidance' (5)
        self.assertEqual(impact_score('Software second quarter review', 'stock'), 0)
        self.assertGreater(impact_score('Fed warns of war impact on SEC probe', 'stock'), 10)

    def test_daily_digest_renders_negative_outlook_in_red(self):
        from reporting.line_report_renderer import LineReportRenderer

        card = LineReportRenderer.render_daily_digest_card(
            summary_text='สรุป 1 ตัว',
            attention_count=1,
            top_stocks=[{'symbol': 'GOOG', 'price': '180.00', 'outlook': 'Negative', 'reason': 'ข่าวลบ', 'reason_bucket': 'news'}],
        )
        self.assertIn('#B42318', str(card))


if __name__ == '__main__':
    unittest.main()
