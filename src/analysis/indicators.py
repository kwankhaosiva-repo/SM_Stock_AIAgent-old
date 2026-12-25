from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd


def _empty_indicators() -> Dict[str, Any]:
    """Full key set with neutral values — returned when there is no data."""
    return {
        'rsi': 'N/A',
        'sma20': 'N/A',
        'sma50': 'N/A',
        'volatility': 'N/A',
        'support': '-',
        'resistance': '-',
        'year_high': '-',
        'year_low': '-',
        'ema20': 'N/A',
        'ema50': 'N/A',
        'ema200': 'N/A',
        'boll_lower': 'N/A',
        'boll_upper': 'N/A',
        'macd': 'N/A',
        'macd_signal': 'N/A',
        'macd_hist': 'N/A',
        'avg5': 'N/A',
        'momentum5': 'N/A',
        'consolidation': 'N/A',
        'obv_trend': 'N/A',
        'volume_ratio': 'N/A',
        'vwap20': 'N/A',
        'poc60': 'N/A',
    }


def _price_decimals(reference_price: float) -> int:
    """Use 4 decimals for Forex/sub-dollar assets (< 2.0), 2 decimals otherwise."""
    return 4 if abs(reference_price) < 2.0 else 2


def _fmt_price(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def _align_prices_volumes(
    prices: Iterable[float],
    volumes: Optional[Iterable[float]],
) -> tuple[List[float], Optional[List[float]]]:
    """Filter NaN prices; keep volumes aligned when supplied at matching length."""
    raw_prices = list(prices)
    raw_volumes = list(volumes) if volumes is not None else None
    aligned = raw_volumes is not None and len(raw_volumes) == len(raw_prices)

    price_list: List[float] = []
    volume_list: List[float] = []
    for i, p in enumerate(raw_prices):
        try:
            pf = float(p)
        except (TypeError, ValueError):
            continue
        if math.isnan(pf):
            continue
        price_list.append(pf)
        if aligned:
            try:
                volume_list.append(float(raw_volumes[i]))  # type: ignore[index]
            except (TypeError, ValueError):
                volume_list.append(0.0)
    return price_list, (volume_list if aligned else None)


def calculate_indicators(
    prices: Iterable[float],
    volumes: Optional[Iterable[float]] = None,
) -> Dict[str, Any]:
    """Calculate presentation-ready technical indicators deterministically in Python.

    Returns, in addition to the classic keys (rsi, sma20, sma50, volatility,
    support, resistance, year_high, year_low):
          - ema20 / ema50 / ema200: str  (exponential moving averages)
          - boll_lower / boll_upper: str (Bollinger Band 20 periods, +/-2 sigma)
          - macd / macd_signal / macd_hist: str (12/26/9 MACD line, signal, histogram)
          - avg5: str            (5-day average price)
          - momentum5: str       (5-day price change, "+X.X%"/"-X.X%")
          - consolidation: str   (10-day range as % of mean — how sideways it is)
          - obv_trend: str       ("rising"/"falling"/"flat", needs `volumes`)

    All values are presentation-ready strings; 'N/A'/'-' when not computable.
    """
    price_list, volume_list = _align_prices_volumes(prices, volumes)
    series = pd.Series(price_list, dtype='float64').dropna()

    if series.empty:
        return _empty_indicators()

    out = _empty_indicators()
    dec = _price_decimals(float(series.iloc[-1]))

    # SMA 20
    sma20 = 'N/A'
    if len(series) >= 20:
        sma20 = _fmt_price(float(series.rolling(window=20).mean().iloc[-1]), dec)
    elif len(series) >= 5:
        sma20 = _fmt_price(float(series.mean()), dec)

    # SMA 50
    sma50 = 'N/A'
    if len(series) >= 50:
        sma50 = _fmt_price(float(series.rolling(window=50).mean().iloc[-1]), dec)

    # RSI 14 (Wilder's Smoothing — matches TradingView / Yahoo Finance)
    rsi = 'N/A'
    if len(series) >= 15:
        delta = series.diff()
        gain = delta.clip(lower=0).ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
        last_loss = loss.iloc[-1]
        last_gain = gain.iloc[-1]

        if pd.isna(last_gain) or pd.isna(last_loss):
            rsi = 'N/A'
        elif last_loss == 0:
            rsi = '100.00' if last_gain > 0 else '50.00'
        else:
            rs = last_gain / last_loss
            rsi_val = 100 - (100 / (1 + rs))
            rsi = f"{rsi_val:.2f}"

    # Volatility (Annualized 30-day standard deviation of log returns)
    volatility = 'N/A'
    if len(series) >= 10:
        ratio = (series / series.shift(1)).dropna()
        log_returns = ratio[ratio > 0].apply(math.log)
        if not log_returns.empty:
            daily_std = log_returns.tail(30).std()
            if not pd.isna(daily_std):
                annual_vol = daily_std * math.sqrt(252) * 100
                volatility = f"{annual_vol:.1f}%"

    # Support & Resistance (recent 20-30 periods swing min/max)
    window = min(len(series), 30)
    recent = series.tail(window)
    support = _fmt_price(float(recent.min()), dec)
    resistance = _fmt_price(float(recent.max()), dec)

    # Year high & low
    year_high = _fmt_price(float(series.max()), dec)
    year_low = _fmt_price(float(series.min()), dec)

    out.update({
        'rsi': rsi,
        'sma20': sma20,
        'sma50': sma50,
        'volatility': volatility,
        'support': support,
        'resistance': resistance,
        'year_high': year_high,
        'year_low': year_low,
    })

    # --- EMA 20 / 50 / 200 (span = period; needs at least `period` bars) ---
    def _ema(n: int) -> str:
        if len(series) >= n:
            return _fmt_price(float(series.ewm(span=n, adjust=False).mean().iloc[-1]), dec)
        return 'N/A'

    out['ema20'] = _ema(20)
    out['ema50'] = _ema(50)
    out['ema200'] = _ema(200)

    # --- Bollinger Bands (20 periods, +/- 2 standard deviations) ---
    if len(series) >= 20:
        window20 = series.tail(20)
        basis = float(window20.mean())
        sd = float(window20.std(ddof=0))
        out['boll_lower'] = _fmt_price(basis - 2 * sd, dec)
        out['boll_upper'] = _fmt_price(basis + 2 * sd, dec)

    # --- MACD (12/26/9): line, signal, histogram ---
    if len(series) >= 35:
        ema12 = series.ewm(span=12, adjust=False).mean()
        ema26 = series.ewm(span=26, adjust=False).mean()
        macd_line = ema12 - ema26
        signal_line = macd_line.ewm(span=9, adjust=False).mean()
        macd_dec = 4 if dec == 4 else 3
        out['macd'] = f"{macd_line.iloc[-1]:.{macd_dec}f}"
        out['macd_signal'] = f"{signal_line.iloc[-1]:.{macd_dec}f}"
        out['macd_hist'] = f"{(macd_line - signal_line).iloc[-1]:.{macd_dec}f}"

    # --- 5-day average price + 5-day momentum ---
    if len(series) >= 5:
        out['avg5'] = _fmt_price(float(series.tail(5).mean()), dec)
    if len(series) >= 6:
        change5 = (series.iloc[-1] / series.iloc[-6] - 1) * 100
        out['momentum5'] = f"{change5:+.1f}%"

    # --- Consolidation: 10-day range as % of the 10-day mean (how sideways) ---
    if len(series) >= 10:
        w10 = series.tail(10)
        mean10 = w10.mean()
        if mean10:
            out['consolidation'] = f"{(w10.max() - w10.min()) / mean10 * 100:.1f}%"

    # --- OBV trend + Relative Volume (RVOL = latest vol / 20d avg vol) ---
    if volume_list and len(volume_list) == len(price_list) and len(price_list) >= 3:
        vol_series = pd.Series(volume_list, dtype='float64')
        direction = series.diff().fillna(0).apply(lambda d: 1.0 if d > 0 else (-1.0 if d < 0 else 0.0))
        obv = (direction * vol_series).cumsum()
        lookback = min(20, len(obv) - 1)
        delta = obv.iloc[-1] - obv.iloc[-1 - lookback]
        if delta > 0:
            out['obv_trend'] = 'rising'
        elif delta < 0:
            out['obv_trend'] = 'falling'
        else:
            out['obv_trend'] = 'flat'

        if len(vol_series) >= 5:
            avg_vol = float(vol_series.tail(min(20, len(vol_series))).mean())
            latest_vol = float(vol_series.iloc[-1])
            if avg_vol > 0 and latest_vol > 0:
                out['volume_ratio'] = f"{latest_vol / avg_vol:.2f}x"

        # --- Rolling 20-day VWAP (institutional average cost proxy) ---
        clean_volumes = vol_series.fillna(0.0).clip(lower=0.0)
        vwap_window = min(20, len(series))
        price_tail = series.tail(vwap_window)
        volume_tail = clean_volumes.tail(vwap_window)
        total_volume = float(volume_tail.sum())
        if vwap_window >= 5 and total_volume > 0:
            vwap_val = float((price_tail * volume_tail).sum() / total_volume)
            out['vwap20'] = _fmt_price(vwap_val, dec)

        # --- 60-day Point of Control (POC: highest-volume price zone) ---
        poc_window = min(60, len(series))
        poc_prices = series.tail(poc_window).tolist()
        poc_volumes = clean_volumes.tail(poc_window).tolist()
        if poc_window >= 10 and sum(poc_volumes) > 0:
            p_min, p_max = min(poc_prices), max(poc_prices)
            if p_max > p_min:
                num_bins = 12
                step = (p_max - p_min) / num_bins
                bin_vols = [0.0] * num_bins
                for price_val, vol_val in zip(poc_prices, poc_volumes):
                    if vol_val <= 0:
                        continue
                    idx = min(num_bins - 1, int((price_val - p_min) / step))
                    bin_vols[idx] += vol_val
                best_idx = max(range(num_bins), key=lambda i: bin_vols[i])
                if bin_vols[best_idx] > 0:
                    poc_mid = p_min + (best_idx + 0.5) * step
                    out['poc60'] = _fmt_price(poc_mid, dec)
            else:
                out['poc60'] = _fmt_price(p_min, dec)

    return out


def infer_trend(price: float, technicals: Dict[str, Any]) -> str:
    """Explicit, rule-based trend classification used strictly as evidence, never trade advice."""
    sma50 = technicals.get('sma50')
    sma20 = technicals.get('sma20')

    # Try SMA50 first, then SMA20
    benchmark = None
    for candidate in (sma50, sma20):
        if candidate not in (None, 'N/A', '-', ''):
            try:
                benchmark = float(candidate)
                break
            except (ValueError, TypeError):
                pass

    if benchmark is None or price <= 0:
        return 'Neutral'

    if price >= benchmark * 1.01:
        return 'Positive'
    elif price <= benchmark * 0.99:
        return 'Cautious'
    return 'Neutral'
