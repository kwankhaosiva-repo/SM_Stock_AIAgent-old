"""Crypto fundamentals & DeFi TVL provider (CoinGecko Demo + DefiLlama public API).

Fetches token valuation/supply metrics (Market Cap, FDV, Circulating/Max Supply,
FDV/Market Cap ratio) from CoinGecko Demo API and chain TVL from DefiLlama's
keyless public API. Cached in store.financial_cache to stay well within free tiers.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

from config import Config
import store

logger = logging.getLogger(__name__)

_COINGECKO_BASE = 'https://api.coingecko.com/api/v3'
_DEFILLAMA_CHAINS_URL = 'https://api.llama.fi/v2/chains'
_CACHE_HOURS = 6

# Map common ticker bases to CoinGecko IDs and DefiLlama chain names.
_SYMBOL_MAP: Dict[str, tuple[str, Optional[str]]] = {
    'BTC': ('bitcoin', 'Bitcoin'),
    'ETH': ('ethereum', 'Ethereum'),
    'SOL': ('solana', 'Solana'),
    'XRP': ('ripple', None),
    'BNB': ('binancecoin', 'BSC'),
    'ADA': ('cardano', 'Cardano'),
    'DOGE': ('dogecoin', None),
    'AVAX': ('avalanche-2', 'Avalanche'),
    'DOT': ('polkadot', None),
    'LINK': ('chainlink', None),
    'MATIC': ('matic-network', 'Polygon'),
    'POL': ('polygon-ecosystem-token', 'Polygon'),
    'SUI': ('sui', 'Sui'),
    'TON': ('the-open-network', 'TON'),
    'NEAR': ('near', 'Near'),
    'ARB': ('arbitrum', 'Arbitrum'),
    'OP': ('optimism', 'Optimism'),
    'LTC': ('litecoin', None),
    'UNI': ('uniswap', None),
    'ATOM': ('cosmos', None),
}


def _resolve_crypto(symbol: str) -> tuple[Optional[str], Optional[str]]:
    clean = (symbol or '').upper().strip()
    base = clean.split('-', 1)[0]
    for suffix in ('USD', 'USDT', 'THB'):
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
            break
    return _SYMBOL_MAP.get(base, (None, None))


def _fetch_coingecko_market(coin_id: str) -> Dict[str, Any]:
    headers: Dict[str, str] = {}
    if Config.COINGECKO_API_KEY:
        headers['x-cg-demo-api-key'] = Config.COINGECKO_API_KEY
    resp = requests.get(
        f'{_COINGECKO_BASE}/coins/markets',
        params={'vs_currency': 'usd', 'ids': coin_id},
        headers=headers,
        timeout=10,
    )
    resp.raise_for_status()
    rows = resp.json() or []
    if not rows:
        return {}
    row = rows[0]
    mcap = row.get('market_cap')
    fdv = row.get('fully_diluted_valuation')
    fdv_ratio = round(float(fdv) / float(mcap), 2) if (mcap and fdv and float(mcap) > 0) else None
    return {
        'market_cap_usd': mcap,
        'fdv_usd': fdv,
        'fdv_to_mcap': fdv_ratio,
        'circulating_supply': row.get('circulating_supply'),
        'total_supply': row.get('total_supply'),
        'max_supply': row.get('max_supply'),
    }


def _fetch_defillama_tvl(chain_name: str, force_refresh: bool = False) -> Optional[float]:
    cache_key = 'defillama_chains'
    cache_hours = getattr(Config, 'CRYPTO_CACHE_HOURS', _CACHE_HOURS)
    cached = None if force_refresh else store.get_financial_cache(cache_key, cache_hours)
    cached_data = cached.get('data') if isinstance(cached, dict) else None
    chains = cached_data.get('chains') if isinstance(cached_data, dict) else None
    if not isinstance(chains, list):
        resp = requests.get(_DEFILLAMA_CHAINS_URL, timeout=10)
        resp.raise_for_status()
        chains = resp.json() or []
        store.save_financial_cache(cache_key, {'chains': chains}, 'defillama')

    target = chain_name.lower()
    for ch in chains:
        if str(ch.get('name') or '').lower() == target:
            tvl = ch.get('tvl')
            return float(tvl) if tvl is not None else None
    return None


def get_crypto_metrics(symbol: str, force_refresh: bool = False) -> Dict[str, Any]:
    """Return cached CoinGecko valuation/supply + DefiLlama TVL for BTC/Altcoins."""
    coin_id, chain_name = _resolve_crypto(symbol)
    if not coin_id:
        return {}

    cache_key = f'crypto_{coin_id}'
    cache_hours = getattr(Config, 'CRYPTO_CACHE_HOURS', _CACHE_HOURS)
    if not force_refresh:
        cached = store.get_financial_cache(cache_key, cache_hours)
        if cached and isinstance(cached.get('data'), dict):
            return dict(cached['data'])

    result: Dict[str, Any] = {'coin_id': coin_id}
    try:
        result.update(_fetch_coingecko_market(coin_id))
    except (requests.RequestException, ValueError, KeyError) as exc:
        logger.warning('CoinGecko fetch failed for %s: %s', coin_id, exc)

    if chain_name:
        try:
            tvl = _fetch_defillama_tvl(chain_name, force_refresh=force_refresh)
            if tvl is not None:
                result['chain_tvl_usd'] = tvl
                result['chain_name'] = chain_name
        except (requests.RequestException, ValueError, KeyError) as exc:
            logger.warning('DefiLlama fetch failed for %s: %s', chain_name, exc)

    if len(result) > 1:
        store.save_financial_cache(cache_key, result, 'coingecko+defillama')
        return result
    return {}


def _fmt_usd_compact(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ''
    if v >= 1e12:
        return f"${v / 1e12:.2f}T"
    if v >= 1e9:
        return f"${v / 1e9:.2f}B"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    return f"${v:,.0f}"


def format_crypto_context(metrics: Dict[str, Any]) -> str:
    """Format crypto valuation/supply/TVL metrics into a concise Thai prompt line."""
    if not metrics:
        return ''
    parts = []
    mcap = _fmt_usd_compact(metrics.get('market_cap_usd'))
    if mcap:
        parts.append(f"Market Cap {mcap}")
    fdv = _fmt_usd_compact(metrics.get('fdv_usd'))
    if fdv:
        ratio = metrics.get('fdv_to_mcap')
        ratio_str = f" (FDV/MCap {ratio:.2f}x)" if ratio is not None else ''
        parts.append(f"FDV {fdv}{ratio_str}")
    circ = metrics.get('circulating_supply')
    max_s = metrics.get('max_supply')
    if circ and max_s and float(max_s) > 0:
        pct = (float(circ) / float(max_s)) * 100.0
        parts.append(f"หมุนเวียน {pct:.1f}% ของ Max Supply")
    tvl = _fmt_usd_compact(metrics.get('chain_tvl_usd'))
    if tvl:
        cname = metrics.get('chain_name') or 'Chain'
        parts.append(f"TVL ({cname}) {tvl}")
    return '; '.join(parts)
