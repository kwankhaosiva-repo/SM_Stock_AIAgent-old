"""FRED (Federal Reserve Economic Data) macro provider with 24h global cache.

Fetches daily U.S. macroeconomic benchmarks used across gold, forex, BTC,
and long-term equity analysis:
  - DFII10   : 10-Year TIPS Real Yield (%)
  - DTWEXBGS : Nominal Broad U.S. Dollar Index (free substitute for DXY)

Cached once per day in store.financial_cache under '__MACRO_FRED__' so all
users share a single 2-request/day footprint regardless of user scale.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

from config import Config
import store

logger = logging.getLogger(__name__)

_FRED_BASE = 'https://api.stlouisfed.org/fred/series/observations'
_CACHE_KEY = 'macro_fred'
_CACHE_HOURS = 24

_SERIES = (
    ('real_yield_10y', 'DFII10'),
    ('usd_broad_index', 'DTWEXBGS'),
)


def _fetch_latest_pair(series_id: str, api_key: str) -> Optional[Dict[str, Any]]:
    """Return latest non-missing observation plus previous value for daily change."""
    resp = requests.get(
        _FRED_BASE,
        params={
            'series_id': series_id,
            'api_key': api_key,
            'file_type': 'json',
            'sort_order': 'desc',
            'limit': 10,
        },
        timeout=10,
    )
    resp.raise_for_status()
    observations = resp.json().get('observations') or []
    valid = []
    for obs in observations:
        raw_val = obs.get('value')
        if raw_val in (None, '', '.'):
            continue
        try:
            valid.append({'date': str(obs.get('date') or ''), 'value': float(raw_val)})
        except (TypeError, ValueError):
            continue
        if len(valid) >= 2:
            break
    if not valid:
        return None
    latest = valid[0]
    prev = valid[1] if len(valid) > 1 else None
    change = round(latest['value'] - prev['value'], 4) if prev else None
    return {
        'value': round(latest['value'], 2),
        'change': round(change, 2) if change is not None else None,
        'date': latest['date'],
    }


def get_macro_snapshot(force_refresh: bool = False) -> Dict[str, Any]:
    """Return cached FRED macro snapshot (real yield + broad USD index)."""
    cache_hours = getattr(Config, 'FRED_CACHE_HOURS', _CACHE_HOURS)
    if not force_refresh:
        cached = store.get_financial_cache(_CACHE_KEY, cache_hours)
        if cached and isinstance(cached.get('data'), dict):
            return dict(cached['data'])

    api_key = Config.FRED_API_KEY
    if not api_key:
        return {}

    result: Dict[str, Any] = {}
    for field_name, series_id in _SERIES:
        try:
            entry = _fetch_latest_pair(series_id, api_key)
            if entry:
                result[field_name] = entry
        except (requests.RequestException, ValueError, KeyError) as exc:
            logger.warning('FRED fetch failed for %s: %s', series_id, exc)

    if result:
        store.save_financial_cache(_CACHE_KEY, result, 'fred')
    return result


def format_macro_context(macro: Dict[str, Any]) -> str:
    """Format macro snapshot into a concise Thai prompt snippet for LLM analysis."""
    if not macro:
        return ''
    parts = []
    ry = macro.get('real_yield_10y')
    if isinstance(ry, dict) and ry.get('value') is not None:
        chg = f" ({ry['change']:+.2f})" if ry.get('change') is not None else ''
        date_str = f" ณ {ry['date']}" if ry.get('date') else ''
        parts.append(f"Real Yield สหรัฐ 10Y (TIPS/DFII10): {ry['value']:.2f}%{chg}{date_str}")
    usd = macro.get('usd_broad_index')
    if isinstance(usd, dict) and usd.get('value') is not None:
        chg = f" ({usd['change']:+.2f})" if usd.get('change') is not None else ''
        date_str = f" ณ {usd['date']}" if usd.get('date') else ''
        parts.append(f"ดัชนีดอลลาร์ (FRED Broad USD): {usd['value']:.2f}{chg}{date_str}")
    return '; '.join(parts)
