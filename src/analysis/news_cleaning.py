"""News cleaning, dedup and impact-ranking helpers.

The upstream source is Google News RSS titles which are messy: long redirect
URLs, "$undefined$" template artifacts, duplicated stories across publishers
and mixed company/macro items. This module turns them into a clean ranked list
so the AI receives a small high-signal digest instead of raw noise.
"""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
from typing import Any, Dict, Iterable, List

_URL_RE = re.compile(r'https?://\S+')
_UNDEFINED_RE = re.compile(r'\$[^$]{0,40}undefined[^$]{0,40}\$', re.IGNORECASE)
_STRAY_DOLLAR_RE = re.compile(r'\$undefined\$|\$(?=\s)|(?<=\s)\$')
# Publisher tail: Google News titles end with " - Publisher"
_PUBLISHER_TAIL_RE = re.compile(r'\s+-\s+([A-Za-z0-9ก-๙.\' ]{2,40})$')

# Thai/English keyword weights — higher = likely bigger price mover.
_IMPACT_KEYWORDS: List[tuple[str, int]] = [
    ('งบ', 5), ('กำไร', 5), ('ผลประกอบการ', 5), ('earnings', 5), ('guidance', 5),
    ('ซื้อกิจการ', 5), ('เข้าซื้อ', 5), ('ควบรวม', 5), ('merger', 5), ('acquisition', 5),
    ('ปันผล', 4), ('dividend', 4), ('buyback', 4), ('แตกพาร์', 3), ('split', 3),
    ('ลดทุน', 5), ('เพิ่มทุน', 4), ('คดี', 4), ('ฟ้อง', 4), ('lawsuit', 4), ('probe', 4),
    ('fda', 4), ('ภาษี', 3), ('tariff', 4), ('แบน', 4), ('ห้าม', 3),
    ('ราคาน้ำมัน', 3), ('ดอกเบี้ย', 4), ('เฟด', 4), ('fed', 4), ('เงินบาท', 4),
    ('gdp', 3), ('เงินเฟ้อ', 4), ('inflation', 4), ('cpi', 4), ('nfp', 4),
    ('rate cut', 5), ('rate hike', 5), ('central bank', 4), ('ธนาคารกลาง', 4), ('ธปท', 4), ('boj', 4),
    ('dxy', 4), ('dollar', 3), ('ดอลลาร์', 4), ('real yield', 5), ('bond yield', 4), ('ทองคำ', 4), ('gold', 3),
    ('etf', 5), ('halving', 5), ('on-chain', 4), ('liquidation', 4), ('unlock', 4), ('ปลดล็อก', 4),
    ('hack', 5), ('แฮก', 5), ('sec', 4), ('stablecoin', 4), ('สงคราม', 4), ('war', 4),
    ('กระทบ', 3), ('ทยอยซื้อ', 2), ('ทยอยขาย', 2), ('ส่งออก', 3), ('สัญญา', 2),
]

_MACRO_HINTS = (
    '[macro]', 'ดัชนี', 'ตลาดหุ้น', 'set ', 'dow ', 'nasdaq', 's&p',
    'เฟด', 'fed ', 'ธปท', 'แบงก์ชาติ', 'oil', 'น้ำมัน', 'ทองคำ', 'ผู้ลงทุนรายใหญ่',
)

_MACRO_PRIMARY_ASSETS = {'gold', 'forex', 'btc'}


def _parse_pub_ts(raw: str) -> float:
    """Parse RFC-2822 or ISO date strings into UTC epoch seconds for recency tiebreaking."""
    text = str(raw or '').strip()
    if not text:
        return 0.0
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (TypeError, ValueError):
        pass
    try:
        iso_dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if iso_dt.tzinfo is None:
            iso_dt = iso_dt.replace(tzinfo=timezone.utc)
        return iso_dt.timestamp()
    except ValueError:
        pass
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(text[:len(fmt) + 2].strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return 0.0


def clean_headline(title: str) -> str:
    """Remove URLs, $undefined$ artifacts and collapse whitespace."""
    text = str(title or '')
    text = _UNDEFINED_RE.sub('', text)
    text = _URL_RE.sub('', text)
    text = text.replace('$undefined$', '')
    text = _STRAY_DOLLAR_RE.sub('', text)
    text = re.sub(r'\s+', ' ', text).strip()
    # Trim dangling separators left after URL/artifact removal
    text = re.sub(r'[\s\-–—:,(]+$', '', text).strip()
    return text


def publisher_of(title: str) -> str:
    """Extract the trailing publisher name from a Google News title."""
    match = _PUBLISHER_TAIL_RE.search(str(title or ''))
    return match.group(1).strip() if match else ''


def headline_fingerprint(title: str) -> str:
    """Normalize a headline for dedup comparison (drop publisher & digits)."""
    text = clean_headline(title).lower()
    text = _PUBLISHER_TAIL_RE.sub('', text)
    text = re.sub(r'[\d.,%]+', '#', text)
    text = re.sub(r'[^a-z0-9ก-๙#]+', '', text)
    return text


def _keyword_matches(keyword: str, text: str) -> bool:
    """Use word boundaries for ASCII keywords to avoid false positives (e.g. 'war' in 'forward')."""
    if keyword.isascii():
        return re.search(rf'\b{re.escape(keyword)}\b', text) is not None
    return keyword in text


def impact_score(title: str, asset_class: str = 'stock') -> int:
    """Keyword-driven impact estimate calibrated by asset class.

    For equities, company-specific headlines outrank generic macro.
    For macro-driven assets (gold, forex, btc), macro headlines are primary drivers.
    """
    text = str(title or '').lower()
    score = sum(w for kw, w in _IMPACT_KEYWORDS if _keyword_matches(kw, text))
    if any(h in text for h in _MACRO_HINTS):
        if asset_class in _MACRO_PRIMARY_ASSETS:
            score += 1
        else:
            score = max(1, score - 1)
    return score


def clean_and_rank(
    items: Iterable[Dict[str, Any]],
    max_items: int = 8,
    asset_class: str = 'stock',
) -> List[Dict[str, Any]]:
    """Deduplicate + rank news dicts ({title,url,published_at,source_type}).

    Ranking: impact score first, then company news before macro (for stocks),
    then newest published_at first as tiebreaker.
    """
    seen: set[str] = set()
    cleaned: List[Dict[str, Any]] = []
    for item in items:
        title = str(item.get('title') or item.get('headline') or '').strip()
        if not title:
            continue
        clean = clean_headline(title)
        if not clean or len(clean) < 8:
            continue
        fp = headline_fingerprint(clean)
        if fp and fp in seen:
            continue
        seen.add(fp)
        pub_raw = str(item.get('published_at') or '')
        cleaned.append({
            'title': clean,
            'url': str(item.get('url') or ''),
            'published_at': pub_raw,
            'source_type': str(item.get('source_type') or 'news'),
            'publisher': publisher_of(title),
            'impact_score': impact_score(clean, asset_class=asset_class),
            '_pub_ts': _parse_pub_ts(pub_raw),
        })

    prefer_macro = asset_class in _MACRO_PRIMARY_ASSETS
    cleaned.sort(
        key=lambda x: (
            x['impact_score'],
            1 if (x['source_type'] == 'macro_news' if prefer_macro else x['source_type'] == 'company_news') else 0,
            x['_pub_ts'],
        ),
        reverse=True,
    )
    for item in cleaned:
        item.pop('_pub_ts', None)
    return cleaned[:max_items]


def short_line(item: Dict[str, Any], max_len: int = 90) -> str:
    """Compact single-line view for the brief card: title (+ publisher)."""
    publisher = item.get('publisher') or ''
    title = str(item.get('title') or '')
    line = f"{title} — {publisher}" if publisher and publisher not in title else title
    if len(line) > max_len:
        line = line[: max_len - 1].rstrip() + '…'
    return line
