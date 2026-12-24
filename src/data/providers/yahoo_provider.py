from __future__ import annotations

from typing import Any, Dict

from .base import MarketDataProvider


class YahooMarketDataProvider(MarketDataProvider):
    """Fetches market metrics and historical daily closes using yfinance."""

    name: str = 'yahoo_finance'

    def fetch(self, symbol: str) -> Dict[str, Any]:
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError("yfinance is required for YahooMarketDataProvider") from exc

        clean_symbol = symbol.upper().strip()
        ticker = yf.Ticker(clean_symbol)

        price = 0.0
        pe_ratio = None
        div_yield = None
        market_cap = "N/A"
        history_prices = []
        history_volumes = []

        try:
            # 1y window (~250 sessions) so EMA200 / MACD / Bollinger / golden
            # cross have enough bars; 60d was too short for long-term views.
            hist = ticker.history(period="1y")
            if not hist.empty and 'Close' in hist:
                valid = hist.dropna(subset=['Close'])
                history_prices = [float(p) for p in valid['Close'].tolist()]
                if 'Volume' in valid:
                    history_volumes = [float(v) for v in valid['Volume'].tolist()]
                if history_prices:
                    price = history_prices[-1]
        except Exception as exc:
            print(f"[YahooProvider] Error fetching history for {clean_symbol}: {exc}")

        fundamentals: Dict[str, Any] = {}
        try:
            from datetime import datetime, timezone

            info = ticker.info or {}
            current_price = info.get('currentPrice') or info.get('regularMarketPrice')
            if current_price:
                price = float(current_price)

            pe = info.get('trailingPE') or info.get('forwardPE')
            if pe and str(pe) not in ('N/A', 'None'):
                pe_ratio = float(pe)

            # Compute dividend yield accurately: prefer dividendRate / price * 100
            # because yfinance >= 0.2.50 returns dividendYield already in percent
            # (e.g. 0.31 means 0.31%, NOT 31%).
            div_rate = info.get('dividendRate') or info.get('trailingAnnualDividendRate')
            if div_rate is not None and price > 0:
                try:
                    dr = float(div_rate)
                    if dr >= 0:
                        div_yield = round((dr / price) * 100.0, 2)
                except (TypeError, ValueError):
                    pass
            if div_yield is None:
                tay = info.get('trailingAnnualDividendYield')
                if tay is not None and str(tay) not in ('N/A', 'None'):
                    try:
                        val = float(tay)
                        div_yield = round(val * 100.0 if val < 0.25 else val, 2)
                    except (TypeError, ValueError):
                        pass
                else:
                    yd = info.get('dividendYield')
                    if yd is not None and str(yd) not in ('N/A', 'None'):
                        try:
                            div_yield = round(float(yd), 2)
                        except (TypeError, ValueError):
                            pass

            cap = info.get('marketCap')
            if cap:
                market_cap = f"{cap / 1e6:,.2f} M"

            def _opt_num(key: str, scale: float = 1.0, digits: int = 2):
                v = info.get(key)
                if v in (None, 'N/A', 'None', ''):
                    return None
                try:
                    return round(float(v) * scale, digits)
                except (TypeError, ValueError):
                    return None

            pb = _opt_num('priceToBook')
            if pb is not None:
                fundamentals['pb_ratio'] = pb
            roe = _opt_num('returnOnEquity', scale=100.0, digits=1)
            if roe is not None:
                fundamentals['roe'] = roe
            de = _opt_num('debtToEquity', scale=0.01, digits=2)  # Yahoo reports D/E in % (e.g. 150 = 1.50x)
            if de is not None:
                fundamentals['de_ratio'] = de
            pm = _opt_num('profitMargins', scale=100.0, digits=1)
            if pm is not None:
                fundamentals['profit_margin'] = pm
            rev_g = _opt_num('revenueGrowth', scale=100.0, digits=1)
            if rev_g is not None:
                fundamentals['revenue_growth'] = rev_g
            earn_g = _opt_num('earningsGrowth', scale=100.0, digits=1)
            if earn_g is not None:
                fundamentals['earnings_growth'] = earn_g
            fcf = _opt_num('freeCashflow', scale=1e-6, digits=1)  # in millions
            if fcf is not None:
                fundamentals['free_cashflow_m'] = fcf
            if info.get('sector'):
                fundamentals['sector'] = str(info['sector'])
            if info.get('currency'):
                fundamentals['currency'] = str(info['currency'])

            # Event calendar: next earnings date and ex-dividend date
            for raw_key, out_key in (
                ('earningsTimestamp', 'next_earnings'),
                ('earningsTimestampStart', 'next_earnings'),
                ('exDividendDate', 'ex_dividend_date'),
            ):
                ts = info.get(raw_key)
                if ts and out_key not in fundamentals:
                    try:
                        fundamentals[out_key] = datetime.fromtimestamp(
                            int(ts), tz=timezone.utc
                        ).strftime('%Y-%m-%d')
                    except (TypeError, ValueError, OSError):
                        pass
        except Exception as exc:
            print(f"[YahooProvider] Error fetching info for {clean_symbol}: {exc}")

        if price <= 0 and history_prices:
            price = history_prices[-1]

        if price <= 0:
            raise ValueError(f"Could not retrieve valid price for {clean_symbol}")

        return {
            "price": price,
            "pe_ratio": pe_ratio,
            "div_yield": div_yield,
            "history": history_prices,
            "volumes": history_volumes,
            "market_cap": market_cap,
            "technicals": {
                "market_cap": market_cap,
                **fundamentals,
            },
        }
