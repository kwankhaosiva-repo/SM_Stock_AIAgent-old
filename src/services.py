"""Compatibility facade used by LINE handlers and scheduled jobs."""

import time

from analysis.news_analysis import analyze_news
from data.market_snapshot_service import MarketSnapshotService
from reporting.line_report_renderer import LineReportRenderer


def process_stock_list(stocks, callback_func=None, user_id=None, user_settings=None):
    """Generate Market Brief reports (LLM-synthesized news, financials, stats)
    for LINE Report menu and scheduled jobs."""
    bubbles = []
    snapshot_service = MarketSnapshotService()
    settings = user_settings or {}

    for index, item in enumerate(stocks):
        symbol = item.symbol if hasattr(item, 'symbol') else str(item)
        profile = {
            'core_strategy': getattr(item, 'strategy', None) or settings.get('core_strategy', 'AI-Auto'),
            'investment_goal': getattr(item, 'goal', None) or settings.get('investment_goal', 'Medium'),
            'risk_appetite': getattr(item, 'risk', None) or settings.get('risk_appetite', 'Medium'),
            'report_format': getattr(item, 'report_format', None) or settings.get('report_format', 'Short'),
            'portfolio_budget': settings.get('portfolio_budget', 0),
            'risk_per_trade_pct': settings.get('risk_per_trade_pct'),
        }
        try:
            snapshot, _ = snapshot_service.get_or_collect(symbol)
            brief = analyze_news(snapshot, profile=profile)
            brief.setdefault('symbol', snapshot.symbol)
            brief.setdefault('signal', brief.get('impact') or 'Neutral')
            brief.setdefault('metrics', {'price': snapshot.price})
            brief.setdefault('reason_categories', brief.get('reasons') or {})

            # Render Market Brief (Executive Summary) with news, status, advice & copy button
            bubble = LineReportRenderer.render_market_brief_card(snapshot.symbol, brief)
            bubbles.append(bubble)
            if callback_func:
                callback_func(bubble, brief)
        except Exception as exc:
            print(f'[SERVICE] Failed to process {symbol}: {exc}')
            fallback_report = {
                'symbol': symbol,
                'signal': 'Cautious',
                'reason': 'ไม่สามารถสร้างรายงานได้ในขณะนี้',
                'metrics': {},
                'technicals': {},
                'updated_at': '',
            }
            bubble = LineReportRenderer.render_market_brief_card(symbol, fallback_report)
            bubbles.append(bubble)
            if callback_func:
                callback_func(bubble, None)
        if index < len(stocks) - 1:
            time.sleep(1)
    return bubbles
