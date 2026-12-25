"""News -> AI analysis -> Thai advice summary (Market Brief style).

Pipeline: raw RSS headlines -> cleaned/deduped/impact-ranked digest -> LLM
synthesis with a strict JSON contract -> two-level output:

- Card summary (`news_flash`): 2 telegram-style one-liners.
- "News" button detail (`news_detail`): every kept item ranked by market
  impact with publisher, clickable URL and one-line "why it matters".

Reasons are grouped into three buckets so the user can tell WHERE each
conclusion comes from: news / financial statements / accounting-statistics.
Uses the LLMRouter (free-tier failover); falls back to a deterministic
numbers-only summary when no provider answers.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from analysis.indicators import infer_trend
from analysis.investment_framework import compute_risk_plan, get_framework_spec
from analysis.news_cleaning import clean_and_rank, short_line
from data.providers.crypto_metrics_provider import format_crypto_context, get_crypto_metrics
from data.providers.fred_macro_provider import format_macro_context, get_macro_snapshot
from llm_providers import LLMRouter, ProviderError
from models.analysis_models import MarketSnapshotData

_SYSTEM = (
    "คุณเป็นนักวิเคราะห์การเงินชาวไทย เขียนสรุปข่าวหุ้นภาษาไทยแบบ 'โทรเลขย่อ' "
    "สั้น กระชับ ตรงประเด็น ไม่ใช้คำฟุ่มเฟือย ไม่เรียงข่าวทีละข่าวแต่สังเคราะห์รวม "
    "อิงเฉพาะข้อมูลที่ให้ ห้ามการันตีผลกำไร ห้ามเดาข่าวที่ไม่มีในรายการ"
)

_ALLOWED_IMPACT = ('Positive', 'Mixed', 'Negative')


def _extract_cited(text: str) -> List[int]:
    """Which [n] news numbers the analysis actually referenced."""
    import re

    return sorted(set(int(n) for n in re.findall(r"\[(\d+)\]", text or "")))


def _news_digest(
    snapshot: MarketSnapshotData,
    extra_news: Optional[List[str]],
    asset_class: str = 'stock',
) -> tuple[List[Dict[str, Any]], int]:
    """Cleaned, deduped, impact-ranked news with URLs kept for the News view."""
    raw: List[Dict[str, Any]] = [
        {
            'title': s.title,
            'url': s.url,
            'published_at': s.published_at,
            'source_type': s.source_type,
        }
        for s in snapshot.sources
    ]
    for item in extra_news or []:
        raw.append({'title': item, 'url': '', 'published_at': '', 'source_type': 'news'})
    raw_count = len(raw)
    return clean_and_rank(raw, max_items=8, asset_class=asset_class), raw_count


def _fundamental_context(snapshot: MarketSnapshotData) -> str:
    """Summarize verified fundamental & calendar metrics from the snapshot for the AI."""
    tech = snapshot.technicals or {}
    parts: List[str] = []
    if snapshot.pe_ratio not in (None, 'N/A'):
        parts.append(f"P/E {float(snapshot.pe_ratio):.1f}x")
    if tech.get('pb_ratio') is not None:
        parts.append(f"P/BV {tech['pb_ratio']:.2f}x")
    if snapshot.div_yield not in (None, 'N/A'):
        parts.append(f"ปันผล {float(snapshot.div_yield):.2f}%")
    if tech.get('roe') is not None:
        parts.append(f"ROE {tech['roe']:.1f}%")
    if tech.get('de_ratio') is not None:
        parts.append(f"D/E {tech['de_ratio']:.2f}x")
    if tech.get('profit_margin') is not None:
        parts.append(f"อัตรากำไรสุทธิ {tech['profit_margin']:.1f}%")
    if tech.get('revenue_growth') is not None:
        parts.append(f"รายได้โต {tech['revenue_growth']:+.1f}%")
    if tech.get('earnings_growth') is not None:
        parts.append(f"กำไรโต {tech['earnings_growth']:+.1f}%")
    if tech.get('free_cashflow_m') is not None:
        parts.append(f"กระแสเงินสดอิสระ (FCF) {tech['free_cashflow_m']:,.1f}M")
    if tech.get('sector'):
        parts.append(f"กลุ่ม {tech['sector']}")
    if tech.get('next_earnings'):
        parts.append(f"ปฏิทินประกาศงบ: {tech['next_earnings']}")
    if tech.get('ex_dividend_date'):
        parts.append(f"วันขึ้น XD: {tech['ex_dividend_date']}")
    return '; '.join(parts)


def _technical_context(snapshot: MarketSnapshotData) -> str:
    """Human-readable technical state incl. HOW support/resistance were derived."""
    tech = snapshot.technicals
    parts: List[str] = []
    support = tech.get('support')
    resistance = tech.get('resistance')
    if support not in (None, '-', 'N/A') and resistance not in (None, '-', 'N/A'):
        parts.append(
            f"แนวรับ {support} = จุดต่ำสุดย้อนหลัง 30 วันทำการ, แนวต้าน {resistance} = จุดสูงสุดย้อนหลัง 30 วันทำการ"
        )
    rsi = tech.get('rsi')
    if rsi not in (None, '-', 'N/A'):
        stance = 'ใกล้ overbought (ระวังย่อ)' if float(rsi) >= 65 else 'ใกล้ oversold (อาจพ้นตัว)' if float(rsi) <= 35 else 'โซนกลาง'
        parts.append(f"RSI(14) {rsi} ({stance})")
    sma20 = tech.get('sma20')
    sma50 = tech.get('sma50')
    try:
        p = float(snapshot.price)
        s20 = float(sma20) if sma20 not in (None, '-', 'N/A') else None
        s50 = float(sma50) if sma50 not in (None, '-', 'N/A') else None
        if s20 and s50:
            if p > s20 > s50:
                parts.append('ราคายืนเหนือ SMA20 และ SMA50 = แนวโน้มขึ้นทั้งระยะสั้น/กลาง')
            elif p < s20 < s50:
                parts.append('ราคาจมใต้ SMA20 และ SMA50 = แนวโน้มลงชัดเจน')
            else:
                parts.append('เส้น MA ยังไม่เรียงตัว แนวโน้มไม่ชัด')
        ema20 = tech.get('ema20')
        ema50 = tech.get('ema50')
        try:
            if ema20 not in (None, '-', 'N/A') and ema50 not in (None, '-', 'N/A'):
                e20, e50 = float(ema20), float(ema50)
                if e20 > e50:
                    parts.append(f'EMA20 {ema20} อยู่เหนือ EMA50 {ema50} = แนวโน้มระยะกลางเป็นขาขึ้น')
                else:
                    parts.append(f'EMA20 {ema20} อยู่ต่ำกว่า EMA50 {ema50} = แนวโน้มระยะกลางเป็นขาลง')
        except (TypeError, ValueError):
            pass
        macd_hist = tech.get('macd_hist')
        try:
            if macd_hist not in (None, '-', 'N/A'):
                mh = float(macd_hist)
                parts.append(f'MACD histogram {macd_hist} ({"บวก = โมเมนตัมขาขึ้น" if mh > 0 else "ลบ = โมเมนตัมขาลง"})')
        except (TypeError, ValueError):
            pass
        ema200 = tech.get('ema200')
        if ema200 not in (None, '-', 'N/A'):
            try:
                e200 = float(ema200)
                parts.append(
                    f"EMA200 {ema200} ({'ราคาเหนือเส้น 200 วัน = ขาขึ้นระยะยาว' if p >= e200 else 'ราคาต่ำกว่าเส้น 200 วัน = แนวโน้มใหญ่ยังกดดัน'})"
                )
            except (TypeError, ValueError):
                pass
        obv_trend = tech.get('obv_trend')
        if obv_trend in ('rising', 'falling', 'flat'):
            obv_th = {'rising': 'เพิ่มขึ้น (มีแรงซื้อสะสม)', 'falling': 'ลดลง (มีแรงขายออก)', 'flat': 'ทรงตัว'}[obv_trend]
            parts.append(f"OBV {obv_th}")
        rvol = tech.get('volume_ratio')
        if rvol not in (None, '-', 'N/A'):
            parts.append(f"วอลุ่มเทียบค่าเฉลี่ย 20 วัน = {rvol}")
        poc60 = tech.get('poc60')
        if poc60 not in (None, '-', 'N/A'):
            try:
                poc_f = float(poc60)
                poc_pos = (
                    'ราคาอยู่เหนือโซนต้นทุนหนาแน่น = โซนนี้ทำหน้าที่เป็นแนวรับแข็ง'
                    if p >= poc_f
                    else 'ราคาอยู่ใต้โซนต้นทุนหนาแน่น = โซนนี้มีคนติดทุนรอขายเป็นแนวต้าน'
                )
                parts.append(f"โซนต้นทุนหนาแน่น 60 วัน (POC) {poc60} ({poc_pos})")
            except (TypeError, ValueError):
                pass
        vwap20 = tech.get('vwap20')
        if vwap20 not in (None, '-', 'N/A'):
            try:
                vwap_f = float(vwap20)
                v_pos = 'เหนือต้นทุนเฉลี่ย 20 วัน' if p >= vwap_f else 'ต่ำกว่าต้นทุนเฉลี่ย 20 วัน'
                parts.append(f"VWAP 20 วัน {vwap20} ({v_pos})")
            except (TypeError, ValueError):
                pass
        yh = tech.get('year_high')
        yl = tech.get('year_low')
        if yh not in (None, '-', 'N/A') and yl not in (None, '-', 'N/A'):
            yhf, ylf = float(yh), float(yl)
            if yhf > ylf:
                pos = ((p - ylf) / (yhf - ylf)) * 100
                parts.append(f"ราคาอยู่ {pos:.0f}% ของช่วง 52 สัปดาห์ ({ylf:,.2f}–{yhf:,.2f})")
    except (TypeError, ValueError):
        pass
    return '; '.join(parts)


def _stat_reasons(snapshot: MarketSnapshotData) -> List[str]:
    """Deterministic reasons derived from accounting/statistical numbers."""
    reasons: List[str] = []
    tech = snapshot.technicals
    support = tech.get('support')
    resistance = tech.get('resistance')
    if support not in (None, '-', 'N/A') and resistance not in (None, '-', 'N/A'):
        reasons.append(
            f"แนวรับ/แนวต้าน {support}/{resistance} คำนวณจาก จุดต่ำสุด-สูงสุดราคาย้อนหลัง 30 วันทำการ (swing low/high)"
        )
    rsi = tech.get('rsi')
    if rsi not in (None, '-', 'N/A'):
        try:
            r = float(rsi)
            stance = (
                'เขต overbought ระวังย่อ' if r >= 65
                else 'เขต oversold จังหวะเด้งมีโอกาส' if r <= 35
                else 'โซนกลาง โมเมนตัมไม่บ่งชี้ทิศทาง'
            )
            reasons.append(f"RSI(14) = {rsi} ({stance})")
        except (TypeError, ValueError):
            pass
    pe = snapshot.pe_ratio
    if pe not in (None, '-', 'N/A', 0):
        try:
            reasons.append(f"P/E = {float(pe):.1f} เท่า — นั่นคือราคาที่ผู้ลงทุนยอมจ่ายต่อกำไร 1 บาทต่อปี")
        except (TypeError, ValueError):
            pass
    return reasons


def _fallback_brief(
    snapshot: MarketSnapshotData, digest: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Deterministic brief when every AI provider failed."""
    outlook = infer_trend(snapshot.price, snapshot.technicals)
    flash = [short_line(item) for item in digest[:2]]
    detail = [
        {
            'no': idx,
            'title': item['title'][:120],
            'publisher': item.get('publisher') or '',
            'url': item.get('url') or '',
            'impact': 'Mixed',
            'why': 'โหมดสำรอง: ยังไม่มีการวิเคราะห์จาก AI — อ่านหัวข้อข่าวพร้อมลิงก์ด้านล่างประกอบการตัดสินใจ',
        }
        for idx, item in enumerate(digest[:5], 1)
    ]
    stat_reasons = _stat_reasons(snapshot)
    advice: List[str] = [
        "ติดตามข่าวที่อ้างอิงด้านบนก่อนตัดสินใจ (AI วิเคราะห์ไม่ได้ในรอบนี้)"
    ]
    if stat_reasons:
        advice.append(stat_reasons[0])
    return {
        "summary": (
            f"{snapshot.symbol} ราคา {snapshot.price:,.2f} มุมมองเชิงเทคนิค {outlook} "
            "(โหมดสำรอง: AI ไม่พร้อมใช้ สรุปจากตัวเลขล้วน)"
        ),
        "impact": "Mixed",
        "news_flash": flash,
        "news_detail": detail,
        "reasons": {"news": [], "financials": [], "stats": stat_reasons[:2]},
        "advice": advice,
        "disclaimer": "ข้อมูลเพื่อประกอบการพิจารณา ไม่ใช่คำแนะนำการลงทุน",
        # Legacy keys for older renderers (web chat / discord)
        "news": flash,
    }


def _validate_detail(data: Any, digest: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sanitize AI news_detail anchored to digest numbers.

    The AI returns `no` referencing the numbered digest; title/publisher/url
    always come from the canonical digest entry (so paraphrased or typo'd AI
    titles can never create duplicates or fabricated URLs). Impact/why are
    taken from the AI. Digest items the AI skipped are appended at the end.
    """
    from analysis.news_cleaning import headline_fingerprint

    by_no = {idx: item for idx, item in enumerate(digest, 1)}
    fp_to_no = {headline_fingerprint(item['title']): idx for idx, item in by_no.items()}
    details: List[Dict[str, Any]] = []
    used_nos: set[int] = set()

    def _entry(no: int, impact: str, why: str) -> Dict[str, Any]:
        src = by_no[no]
        return {
            'no': no,
            'title': src['title'][:140],
            'publisher': src.get('publisher') or '',
            'url': src.get('url') or '',
            'impact': impact if impact in _ALLOWED_IMPACT else 'Mixed',
            'why': str(why or '')[:220],
        }

    for raw in list(data or [])[:8]:
        if not isinstance(raw, dict) or len(details) >= 6:
            continue
        impact = str(raw.get('impact') or 'Mixed')
        why = str(raw.get('why') or '')
        try:
            no = int(raw.get('no'))
        except (TypeError, ValueError):
            no = 0
        if no in by_no and no not in used_nos:
            used_nos.add(no)
            details.append(_entry(no, impact, why))
            continue
        # Missing/bad number — match by title fingerprint against the digest.
        fp = headline_fingerprint(str(raw.get('title') or ''))
        matched = fp_to_no.get(fp)
        if matched and matched not in used_nos:
            used_nos.add(matched)
            details.append(_entry(matched, impact, why))

    # Fill digest items the AI skipped (keeps the News view complete)
    for no in by_no:
        if len(details) >= 6:
            break
        if no not in used_nos:
            used_nos.add(no)
            details.append(_entry(no, 'Mixed', ''))

    details = [d for d in details if d['title']]
    details.sort(key=lambda d: d['no'])  # keep digest impact ranking order
    for i, d in enumerate(details, 1):
        d['no'] = i
    return details


def _reasons_block(reasons: Dict[str, Any]) -> str:
    """Flatten categorized reasons for the AI prompt/legacy consumers."""
    lines: List[str] = []
    for bucket, emoji in (('news', '📰'), ('financials', '🏦'), ('stats', '📊')):
        for item in (reasons.get(bucket) or [])[:2]:
            if item:
                lines.append(f"{emoji} {item}")
    return '\n'.join(lines)


def analyze_news(
    snapshot: MarketSnapshotData,
    profile: Optional[Dict[str, str]] = None,
    extra_news: Optional[List[str]] = None,
    router: Optional[LLMRouter] = None,
) -> Dict[str, Any]:
    """Caller supplies a cached snapshot (and optional raw headlines);
    the AI turn is delegated to the provider router."""
    router = router or LLMRouter()
    spec = get_framework_spec(snapshot.symbol, profile)
    risk_plan = compute_risk_plan(
        snapshot.price, snapshot.technicals, profile, asset_class=spec['asset_class']
    )
    trend = infer_trend(snapshot.price, snapshot.technicals)
    digest, raw_count = _news_digest(snapshot, extra_news, asset_class=spec['asset_class'])
    news_count = len(digest)
    print(f"[NewsPipeline] raw={raw_count} -> kept={news_count} (asset={spec['asset_class']}, clean+dedup+rank, max 8)")
    fund_ctx = _fundamental_context(snapshot)
    tech_ctx = _technical_context(snapshot)
    stat_reasons = _stat_reasons(snapshot)

    # Enrich with cached macro (FRED: DFII10, DTWEXBGS) and crypto (CoinGecko/DefiLlama) data
    macro_ctx = ''
    if spec['asset_class'] in ('gold', 'forex', 'btc', 'altcoin') or spec['horizon'] == 'long_term':
        try:
            macro_ctx = format_macro_context(get_macro_snapshot())
        except Exception as exc:
            print(f"[NewsAnalysis] Macro enrichment skipped: {exc}")

    crypto_ctx = ''
    if spec['asset_class'] in ('btc', 'altcoin'):
        try:
            crypto_ctx = format_crypto_context(get_crypto_metrics(snapshot.symbol))
        except Exception as exc:
            print(f"[NewsAnalysis] Crypto enrichment skipped: {exc}")

    # Numbered digest for the prompt — impact score guides the AI's ranking.
    news_block = '\n'.join(
        f"[{idx}] {item['title']}"
        + (f" (แหล่ง: {item['publisher']})" if item.get('publisher') else '')
        + (f" | url: {item['url']}" if item.get('url') else '')
        + f" | impact_score: {item['impact_score']}"
        for idx, item in enumerate(digest, 1)
    ) or '(ไม่มีข่าวในระบบ)'

    pillars_block = '\n'.join(f"- {p}" for p in spec['focus_pillars'])
    risk_ctx = ''
    if risk_plan.get('available'):
        risk_ctx = (
            f"แผนความเสี่ยงคำนวณจริง: เข้า {risk_plan['entry_display']} | "
            f"ตัดขาดทุน {risk_plan['stop_loss_display']} ({risk_plan['stop_source']}) | "
            f"เป้า {risk_plan['take_profit_display']} ({risk_plan['target_source']}) | "
            f"R:R 1:{risk_plan['rr_ratio']:.2f} | เสี่ยงต่อไม้ {risk_plan['risk_pct']:.1f}%"
        )
        if risk_plan.get('max_units_display') is not None:
            risk_ctx += f" (งบ {risk_plan['portfolio_budget']:,.0f} -> สูงสุด {risk_plan['max_units_display']} หน่วย)"

    prompt = (
        f"{_SYSTEM}\n\n"
        f"สินทรัพย์: {snapshot.symbol} ({spec['asset_label']} · โหมด: {spec['horizon_label']})\n"
        f"คำถามหลักที่ต้องตอบให้ชัด: {spec['core_question']}\n"
        f"ราคาปัจจุบัน {risk_plan.get('entry_display') or f'{snapshot.price:,.2f}'}\n"
        + (f"ข้อมูลงบ/มูลค่า/ปฏิทินจริง: {fund_ctx}\n" if fund_ctx else "ข้อมูลงบ: ไม่มีข้อมูลงบการเงินสำหรับสินทรัพย์นี้ (ให้วิเคราะห์ปัจจัยมหภาคแทน)\n")
        + (f"ข้อมูลมหภาคจริง (FRED): {macro_ctx}\n" if macro_ctx else '')
        + (f"ข้อมูลคริปโตจริง (CoinGecko/DefiLlama): {crypto_ctx}\n" if crypto_ctx else '')
        + f"ปัจจัยหลักที่ต้องใช้ประเมิน:\n{pillars_block}\n\n"
        + f"ข่าวที่คัดกรองแล้วทั้งหมด {news_count} ข่าว (เรียงตามน้ำหนักคร่าวๆ ให้ตรวจสอบซ้ำ):\n"
        + f"{news_block}\n\n"
        + (f"บริบทเทคนิคและวอลุ่ม: {tech_ctx}\n" if tech_ctx else '')
        + (f"{risk_ctx}\n\n" if risk_ctx else '\n')
        + "กฎความแม่นยำ (ห้ามละเมิด):\n"
        + "- อ้างอิงเฉพาะตัวเลขที่มีในข้อมูลด้านบนเท่านั้น ห้ามแต่งตัวเลขหรือข่าวเอง\n"
        + "- ค่า impact (Positive/Mixed/Negative) ต้องสอดคล้องกับเหตุผลและคำแนะนำ หากสัญญาณขัดแย้งกันให้ใช้ Mixed\n"
        + "- หากมีวันประกาศงบ/วันขึ้น XD หรือข่าวอาจถูกตลาดรับรู้ไปแล้ว (priced in) ให้ระบุเตือนสั้นๆ\n\n"
        + "งานของคุณ:\n"
        + "1. ตอบคำถามหลักด้านบนด้วยการสังเคราะห์ข่าว + ปัจจัยหลัก + เทคนิค เป็น 2-3 ประโยคกระชับ (ไม่ใช่เล่าทีละข่าว)\n"
        + "2. จัดอันดับข่าวตามผลกระทบต่อราคาสินทรัพย์นี้ (กระทบหนักสุดมาก่อน) และระบุเพราะอะไรทีละข่าว\n"
        + "3. แยกเหตุผลเป็น 3 หมวด: จากข่าว / จากงบหรือปัจจัยมหภาค / จากตัวเลขสถิติและกราฟ\n"
        + "4. ให้แนวทางปฏิบัติ (Actionable Trigger) ที่ระบุเงื่อนไขราคาและเหตุผลชัดเจน 1-2 ข้อ ห้ามตอบกว้างๆ แค่ 'ควรติดตามข่าวสาร' โดยให้อ้างอิงแนวรับ/แนวต้าน/โซนต้นทุนหนาแน่น (POC)/VWAP และจุดยกเลิกแผน (Stop-Loss) จากข้อมูลจริง\n\n"
        + 'ตอบเป็น JSON เท่านั้น (ห้ามมีข้อความอื่น ห้าม Markdown fence):\n'
        + '{"summary": "สรุปสังเคราะห์ 2-3 ประโยค อ้างเลขข่าว [1][2] ที่ใช้จริง", '
        + '"impact": "Positive|Mixed|Negative", '
        + '"news_flash": ["ข่าวเด่นสุดๆ บรรทัดละข่าว ไม่เกิน 90 ตัวอักษร เอาแค่ 2 ข่าวที่กระทบสุด"], '
        + '"news_detail": [{"no": 1, "title": "หัวข้อข่าว", "publisher": "ชื่อสำนัก", '
        + '"url": "ใช้เฉพาะ url จากรายการด้านบนเท่านั้น ห้ามแต่ง", '
        + '"impact": "Positive|Mixed|Negative", "why": "กระทบราคาอย่างไรเพราะอะไร 1 ประโยค"}'
        + f' (เรียงตามน้ำหนักกระทบสุด ห้ามซ้ำหมายเลข ใช้ครบทุกข่าวที่เกี่ยว)], '
        + '"reasons": {"news": ["เหตุผลจากข่าว ไม่เกิน 2 ข้อ"], '
        + '"financials": ["เหตุผลจากงบ (P/E, P/BV, ROE, D/E, FCF, ปันผล) หรือปัจจัยมหภาค (ดอกเบี้ย/ดอลลาร์/ETF) ไม่เกิน 2 ข้อ"], '
        + '"stats": ["เหตุผลจาก RSI/EMA/MACD/แนวรับต้าน/โซนต้นทุน POC/VWAP/วอลุ่ม ไม่เกิน 2 ข้อ"]}, '
        + '"advice": ["เงื่อนไขเข้า/รอซื้อพร้อมระดับราคาและเหตุผล (เช่น รอย่อทดสอบแนวรับ/POC X หรือรอทะลุแนวต้าน Y พร้อมวอลุ่มสูง และตัดขาดทุนหากหลุด Z)"], '
        + '"disclaimer": "ข้อมูลเพื่อประกอบการพิจารณา ไม่ใช่คำแนะนำการลงทุน"}'
    )

    try:
        raw = router.generate(prompt)
        text = raw.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Local models often wrap JSON in prose — grab first {...} block.
            start, end = text.find('{'), text.rfind('}')
            if start == -1 or end <= start:
                raise
            data = json.loads(text[start:end + 1])

        impact = data.get("impact", "Mixed")
        if impact not in _ALLOWED_IMPACT:
            impact = "Mixed"
        reasons = data.get("reasons") or {}
        if not isinstance(reasons, dict):
            reasons = {}
        advice = [str(a) for a in (data.get("advice") or [])][:2]
        detail = _validate_detail(data.get("news_detail"), digest)
        cited = _extract_cited(str(data.get("summary", "")))
        if not cited and detail:
            cited = [d.get('no') for d in detail[:3] if isinstance(d.get('no'), int)]
        flash = [str(f)[:90] for f in (data.get("news_flash") or [])][:2]
        if not flash:
            flash = [short_line(item) for item in digest[:2]]

        return {
            "summary": str(data.get("summary", ""))[:1200],
            "impact": impact,
            "news_flash": flash,
            "news_detail": detail,
            "reasons": {
                "news": [str(r)[:200] for r in (reasons.get("news") or [])][:2],
                "financials": [str(r)[:200] for r in (reasons.get("financials") or [])][:2],
                "stats": [str(r)[:200] for r in (reasons.get("stats") or [])][:2],
            },
            "advice": advice,
            "disclaimer": data.get(
                "disclaimer", "ข้อมูลเพื่อประกอบการพิจารณา ไม่ใช่คำแนะนำการลงทุน"
            ),
            "provider": router.last_used,
            "news_count": news_count,
            "raw_count": raw_count,
            "news_cited": cited,
            "asset_class": spec['asset_class'],
            "asset_label": spec['asset_label'],
            "horizon": spec['horizon'],
            "horizon_label": spec['horizon_label'],
            "core_question": spec['core_question'],
            "risk_plan": risk_plan,
            "risk_warning": spec['risk_warning'],
            # Legacy keys for older renderers (web chat / discord)
            "news": flash,
        }
    except (ProviderError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        print(f"[NewsAnalysis] AI unavailable ({exc}); using deterministic fallback.")
        fallback = _fallback_brief(snapshot, digest)
        fallback["provider"] = "fallback"
        fallback["news_count"] = news_count
        fallback["raw_count"] = raw_count
        fallback["news_cited"] = []
        fallback["legacy_stats"] = stat_reasons[:2]
        fallback["asset_class"] = spec['asset_class']
        fallback["asset_label"] = spec['asset_label']
        fallback["horizon"] = spec['horizon']
        fallback["horizon_label"] = spec['horizon_label']
        fallback["core_question"] = spec['core_question']
        fallback["risk_plan"] = risk_plan
        fallback["risk_warning"] = spec['risk_warning']
        return fallback
