from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from linebot.models.actions import Action
from linebot.models import flex_message
from analysis.chart_service import ChartService
from analysis.news_cleaning import clean_headline
from reporting.indicator_view import GLOSSARY, build_indicator_sections


class ClipboardAction(Action):
    """Native LINE clipboard action for 1-tap copy to system clipboard."""

    def __init__(self, label=None, clipboard_text=None, **kwargs):
        super(ClipboardAction, self).__init__(**kwargs)
        self.type = 'clipboard'
        self.label = label
        self.clipboard_text = clipboard_text


# Ensure linebot deserializer recognizes native clipboard action
_orig_get_action = getattr(flex_message, 'get_action', None)
if _orig_get_action:
    def _patched_get_action(action):
        if isinstance(action, dict) and action.get('type') == 'clipboard':
            return ClipboardAction(
                label=action.get('label'),
                clipboard_text=action.get('clipboardText') or action.get('clipboard_text'),
            )
        return _orig_get_action(action)
    flex_message.get_action = _patched_get_action

# Reason strings that carry no information for the reader.
_PLACEHOLDER_RE = re.compile(r'ไม่มีข้อมูล|ไม่พบข้อมูล|ไม่สามารถ|ประเมินไม่ได้|^\s*[-–—]?\s*$')
# Citation markers like [6] / [1][3] — meaningful only inside the detail card.
_CITATION_RE = re.compile(r'\s*\[\d+\]\s*')
# Source-bucket tags the AI sometimes embeds — normalized (not stripped) so
# every reason line carries ONE readable provenance tag: [จากข่าว] ฯลฯ
_BUCKET_TAG_RE = re.compile(r'\s*\[(?:จากข่าว|จากงบ(?:การเงิน)?|จากสถิติ|จากตัวเลข(?:สถิติ)?|จากข้อมูลสถิติ|news|financials?|stats?|macro)\]\s*', re.IGNORECASE)

# Advice-tone classifier: each recommendation line gets a traffic-light tag
# (English keywords — visually scannable, as chosen by product decision).
_ADVICE_TONES = {
    'Positive': {'emoji': '●', 'label': 'Positive', 'color': '#16803C'},
    'Negative': {'emoji': '●', 'label': 'Negative', 'color': '#B42318'},
    'Watch': {'emoji': '●', 'label': 'Watch', 'color': '#8A6100'},
}
_ADVICE_NEG_KW = ('ควรขาย', 'ทยอยขาย', 'ลดสัดส่วน', 'หลีกเลี่ยง', 'เสี่ยงขาดทุน', 'กดดัน', 'ลดลง', 'ร่วง', 'ดิ่ง', 'โดนขาย', 'ฟ้อง', 'คดี', 'ปรับลด', 'ต่ำกว่าคาด', 'ขาดทุน', 'sell', 'avoid', 'downside', 'negative', 'threat', 'risk')
_ADVICE_WATCH_KW = ('จับตา', 'ติดตาม', 'รอดู', 'ระวัง', 'รอให้', 'เฝ้าดู', 'ช่วงระวัง', 'โซนกลาง', 'แนวรับ', 'แนวต้าน', 'ผันผวน', 'watch', 'hold', 'monitor', 'wait')
_ADVICE_POS_KW = ('ซื้อ', 'สะสม', 'โอกาส', 'น่าสนใจ', 'แข็งแรง', 'จุดเข้า', 'เป้าหมาย', 'เพิ่มขึ้น', 'เติบโต', 'ขยาย', 'เพิ่มถือ', 'เพิ่มสัดส่วน', 'ซื้อกิจการ', 'ทะลุ', 'ผ่านแนวต้าน', 'ต่ำกว่ามูลค่า', 'ถูกกว่ามูลค่า', 'ขาขึ้น', 'buy', 'accumulate', 'positive', 'upside', 'growth', 'expand')

# Provenance tag shown before EVERY reason line so the reader always knows
# which evidence bucket backs it: news / financial statements / statistics.
_BUCKET_TAGS = {'news': '[จากข่าว]', 'financials': '[จากงบ]', 'stats': '[จากสถิติ]'}


def _advice_tone(text: str) -> Optional[Dict[str, str]]:
    """Traffic-light tag for one advice line; None = neutral (no tag)."""
    t = str(text or '').lower()
    if any(k in t for k in _ADVICE_NEG_KW):
        return _ADVICE_TONES['Negative']
    if any(k in t for k in _ADVICE_WATCH_KW):
        return _ADVICE_TONES['Watch']
    if any(k in t for k in _ADVICE_POS_KW):
        return _ADVICE_TONES['Positive']
    return None


def _reason_tone(text: str) -> Dict[str, str]:
    """Tone for a reason line — NEVER None: lines without a detectable
    signal default to 🟡 Watch so every reason line carries a traffic light."""
    return _advice_tone(text) or _ADVICE_TONES['Watch']
# Stats reasons that merely restate numbers already shown in the metrics grid.
_REDUNDANT_STATS_RE = re.compile(r'^(ราคาล่าสุด|RSI\(|ความผันผวน|Volatility|Dividend|P/E)', re.IGNORECASE)


def _clean_reason(text: Any, max_len: int = 110) -> str:
    """Normalize an AI/source reason line: strip URLs/citations, keep one
    provenance tag like [จากข่าว] (tags get re-added per bucket by callers)."""
    cleaned = clean_headline(str(text or ''))
    cleaned = _CITATION_RE.sub(' ', cleaned)
    cleaned = _BUCKET_TAG_RE.sub(' ', cleaned)
    cleaned = re.sub(r'\s{2,}', ' ', cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + '…'
    return cleaned


class LineReportRenderer:
    """Renders evidence-based LINE Flex message components conforming to architectural guidelines."""

    OUTLOOK_CONFIG = {
        'Positive': {'color': '#16803C', 'bg': '#E8F5E9', 'text': 'Positive (เชิงบวก)'},
        'Mixed': {'color': '#8A6100', 'bg': '#FFF8E1', 'text': 'Mixed (ผสมผสาน)'},
        'Neutral': {'color': '#8A6100', 'bg': '#FFF8E1', 'text': 'Neutral (เป็นกลาง)'},
        'Negative': {'color': '#B42318', 'bg': '#FFEBEE', 'text': 'Negative (เชิงลบ)'},
        'Cautious': {'color': '#B42318', 'bg': '#FFEBEE', 'text': 'Cautious (ระมัดระวัง)'},
    }

    @classmethod
    def render_stock_card(cls, report: Dict[str, Any], chart_url: Optional[str] = None) -> Dict[str, Any]:
        """Create a stock report card with 30-day chart, 3 reasons, risks, watch items, and postback buttons."""
        symbol = str(report.get('symbol', 'UNKNOWN')).upper()
        advice = report.get('advice') if isinstance(report.get('advice'), dict) else {}
        outlook = report.get('signal') or advice.get('outlook') or 'Neutral'
        if outlook not in cls.OUTLOOK_CONFIG:
            outlook = 'Neutral'

        cfg = cls.OUTLOOK_CONFIG[outlook]
        metrics = report.get('metrics', {})
        technicals = report.get('technicals', {})
        advice = report.get('advice', {})

        price = metrics.get('price') or report.get('price') or 0.0
        currency = "฿" if symbol.endswith('.BK') else "$"
        price_str = f"{currency} {float(price):,.2f}" if price else "-"

        updated_at = report.get('updated_at') or "ล่าสุด"

        # Chart URL
        if not chart_url:
            history = report.get('history') or []
            if len(history) >= 2:
                chart_url = ChartService.generate_sparkline_url(history, trend=outlook)

        # Reasons section — split into 3 evidence buckets so the user knows
        # WHERE each reason comes from: news / financial statements / stats.
        cats = report.get('reason_categories') or {}
        if not cats:
            # Legacy reports without categories — tag heuristically.
            from workflows.report_workflow import ReportWorkflow
            legacy_advice = advice if isinstance(advice, dict) else advice.to_dict()
            cats = ReportWorkflow._categorized_reasons_from_list(
                legacy_advice.get('reasons') or [report.get('reason') or "ไม่มีข้อมูลเชิงลึก"]
            )
        section_defs = [
            ('news', '[จากข่าว]', cats.get('news') or [], '#16803C', False),
            ('financials', '[จากงบการเงิน]', cats.get('financials') or [], '#1D4ED8', False),
            ('stats', '[จากตัวเลขสถิติ]', cats.get('stats') or [], '#B45309', True),
        ]
        reason_sections = []
        for bucket, title, items, color, drop_redundant in section_defs:
            tag = _BUCKET_TAGS[bucket]
            items = [
                t for t in (_clean_reason(i) for i in items)
                if t and not _PLACEHOLDER_RE.search(t)
                and not (drop_redundant and _REDUNDANT_STATS_RE.match(t))
            ][:2]
            if not items:
                continue
            rows = []
            for item in items:
                tone = _reason_tone(item)
                prefix = f"{tag} "
                display = f"{prefix}{tone['emoji']} {tone['label']} — {item}" if tone else f"{prefix}{item}"
                rows.append({
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "•", "size": "xs", "color": color, "flex": 0},
                        {"type": "text", "text": display, "size": "xs", "color": "#333333", "wrap": True, "flex": 1},
                    ],
                })
            reason_sections.extend([
                {"type": "text", "text": title, "size": "xs", "weight": "bold", "color": color, "margin": "md"},
                {"type": "box", "layout": "vertical", "margin": "xs", "spacing": "xs", "contents": rows},
            ])
        if not reason_sections:
            reason_sections = [{"type": "text", "text": "ยังไม่มีเหตุผลเชิงประจักษ์ในรอบนี้", "size": "xs", "color": "#9CA3AF"}]

        # Key risk
        risks = advice.get('risks') or ["ควรติดตามข่าวสารและข้อมูลพื้นฐานประกอบการลงทุน"]
        risk_text = str(risks[0]) if risks else "ติดตามความผันผวนของตลาด"

        # Next watch items
        watch_items = advice.get('next_watch_items') or ["ติดตามผลประกอบการไตรมาสถัดไป"]
        watch_text = str(watch_items[0]) if watch_items else "ระดับราคาสำคัญ"

        # Key metrics row
        pe = metrics.get('pe_ratio')
        pe_str = f"{float(pe):.1f}x" if pe not in (None, 'N/A', '-', 0) else "-"
        div_yield = metrics.get('div_yield')
        yield_str = f"{float(div_yield):.1f}%" if div_yield not in (None, 'N/A', '-', 0) else "-"
        rsi_str = str(technicals.get('rsi') or "-")
        vol_str = str(technicals.get('volatility') or "-")

        # Construct Flex bubble
        body_contents = [
            # Header block: Symbol & Outlook badge
            {
                "type": "box",
                "layout": "horizontal",
                "contents": [
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {"type": "text", "text": symbol, "weight": "bold", "size": "xl", "color": "#111827"},
                            {"type": "text", "text": f"อัปเดต: {updated_at}", "size": "xxs", "color": "#6B7280"},
                        ],
                        "flex": 1,
                    },
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {
                                "type": "text",
                                "text": cfg['text'],
                                "size": "xxs",
                                "weight": "bold",
                                "color": cfg['color'],
                                "align": "center",
                            }
                        ],
                        "backgroundColor": cfg['bg'],
                        "cornerRadius": "md",
                        "paddingAll": "6px",
                        "flex": 0,
                    },
                ],
            },
            # Price block
            {
                "type": "box",
                "layout": "horizontal",
                "margin": "md",
                "contents": [
                    {"type": "text", "text": price_str, "size": "xxl", "weight": "bold", "color": "#111827"},
                ],
            },
            {"type": "separator", "margin": "md"},
        ]

        # Add chart if available
        if chart_url:
            body_contents.extend([
                {
                    "type": "box",
                    "layout": "vertical",
                    "margin": "sm",
                    "contents": [
                        {"type": "text", "text": "กราฟแนวโน้มราคา 30 วัน", "size": "xxs", "color": "#6B7280", "align": "center"},
                        {
                            "type": "image",
                            "url": chart_url,
                            "size": "full",
                            "aspectRatio": "2:1",
                            "aspectMode": "fit",
                            "margin": "xs",
                        },
                    ],
                },
                {"type": "separator", "margin": "sm"},
            ])

        # Add metrics grid
        body_contents.append({
            "type": "box",
            "layout": "horizontal",
            "margin": "md",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "P/E", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": pe_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "Dividend", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": yield_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "RSI(14)", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": rsi_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "Volatility", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": vol_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
            ],
        })

        # Technical indicator sections — short / mid / long term, each line
        # carries a traffic light + a beginner explanation of WHAT the value
        # means and WHY it reads positive/negative (deterministic rules).
        indicator_sections = build_indicator_sections(technicals, price)
        if indicator_sections:
            body_contents.append({"type": "separator", "margin": "md"})
            body_contents.append({
                "type": "text",
                "text": "บทวิเคราะห์เชิงเทคนิค (แยกตามช่วงเวลา):",
                "size": "xs", "weight": "bold", "color": "#374151", "margin": "md",
            })
            for sec in indicator_sections:
                body_contents.append({
                    "type": "text", "text": sec['title'],
                    "size": "xs", "weight": "bold", "color": "#1D4ED8", "margin": "md",
                })
                sec_rows = []
                for line in sec['lines']:
                    sec_rows.append({
                        "type": "box",
                        "layout": "vertical",
                        "margin": "xs",
                        "contents": [
                            {
                                "type": "text",
                                "text": f"• {line['label']}: {line['value']} {line['emoji']}",
                                "size": "xs", "weight": "bold", "color": "#1F2937", "wrap": True,
                            },
                            {
                                "type": "text",
                                "text": f"{line['tone_label']} — {line['explain']}",
                                "size": "xxs", "color": "#6B7280", "wrap": True, "margin": "xs",
                                "offsetStart": "12px",
                            },
                        ],
                    })
                body_contents.append({
                    "type": "box", "layout": "vertical", "margin": "xs", "spacing": "xs",
                    "contents": sec_rows,
                })

        # Reasons section
        body_contents.extend([
            {"type": "separator", "margin": "md"},
            {"type": "text", "text": "เหตุผลเชิงประจักษ์ (แยกตามแหล่งข้อมูล):", "size": "xs", "weight": "bold", "color": "#374151", "margin": "md"},
            {
                "type": "box",
                "layout": "vertical",
                "margin": "sm",
                "spacing": "xs",
                "contents": reason_sections,
            },
            # Key Risk section
            {"type": "separator", "margin": "md"},
            {
                "type": "box",
                "layout": "vertical",
                "margin": "sm",
                "contents": [
                    {"type": "text", "text": "ความเสี่ยงสำคัญ:", "size": "xs", "weight": "bold", "color": "#B42318"},
                    {"type": "text", "text": risk_text, "size": "xs", "color": "#4B5563", "wrap": True, "margin": "xs"},
                ],
            },
            # Next to watch
            {
                "type": "box",
                "layout": "vertical",
                "margin": "sm",
                "contents": [
                    {"type": "text", "text": "สิ่งที่ควรติดตามต่อไป:", "size": "xs", "weight": "bold", "color": "#4B5563"},
                    {"type": "text", "text": f"{(_advice_tone(watch_text) or _ADVICE_TONES['Watch'])['emoji']} {watch_text}", "size": "xs", "color": "#4B5563", "wrap": True, "margin": "xs"},
                ],
            },
            # Disclaimer
            {"type": "separator", "margin": "md"},
            {
                "type": "text",
                "text": "ข้อมูลนี้เป็นข้อมูลประกอบการตัดสินใจ ไม่ใช่คำแนะนำการลงทุนเฉพาะบุคคล",
                "size": "xxs",
                "color": "#9CA3AF",
                "wrap": True,
                "margin": "sm",
                "align": "center",
            },
        ])

        # Footer: Postback buttons: "Why?", "News", "Financials", "Refresh", "Schedule"
        footer_contents = {
            "type": "box",
            "layout": "vertical",
            "spacing": "xs",
            "contents": [
                {
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "xs",
                    "contents": [
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "action": {"type": "postback", "label": "💡 Why?", "data": f"action=why&symbol={symbol}"},
                        },
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "action": {"type": "postback", "label": "📰 News", "data": f"action=news&symbol={symbol}"},
                        },
                    ],
                },
                {
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "xs",
                    "contents": [
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "action": {"type": "postback", "label": "📊 Financials", "data": f"action=financials&symbol={symbol}"},
                        },
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "action": {"type": "postback", "label": "🔄 Refresh", "data": f"action=refresh&symbol={symbol}"},
                        },
                    ],
                },
                {
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "xs",
                    "contents": [
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "action": {"type": "postback", "label": "📖 คำศัพท์ (มือใหม่)", "data": "action=glossary"},
                        },
                        {
                            "type": "button",
                            "style": "link",
                            "height": "sm",
                            "action": {"type": "postback", "label": "⏰ Schedule รายงาน", "data": f"action=set_time"},
                        },
                    ],
                },
            ],
        }

        return {
            "type": "bubble",
            "size": "mega",
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": body_contents,
            },
            "footer": footer_contents,
        }

    @classmethod
    def render_market_brief_card(cls, symbol: str, brief: Dict[str, Any]) -> Dict[str, Any]:
        """Render the Market Brief (Executive Summary) as a Flex bubble.

        Accepts either `brief` from analysis.news_analysis.analyze_news
        or `report` from workflows.report_workflow.ReportWorkflow.
        """
        impact = str(brief.get('impact') or brief.get('signal') or 'Neutral')
        if impact not in ('Positive', 'Mixed', 'Negative', 'Neutral', 'Cautious'):
            impact = 'Neutral'
        impact_cfg = {
            'Positive': {'color': '#16803C', 'bg': '#E8F5E9', 'label': 'Positive'},
            'Mixed': {'color': '#8A6100', 'bg': '#FFF8E1', 'label': 'Mixed'},
            'Neutral': {'color': '#8A6100', 'bg': '#FFF8E1', 'label': 'Neutral'},
            'Negative': {'color': '#B42318', 'bg': '#FFEBEE', 'label': 'Negative'},
            'Cautious': {'color': '#B42318', 'bg': '#FFEBEE', 'label': 'Cautious'},
        }.get(impact, {'color': '#8A6100', 'bg': '#FFF8E1', 'label': 'Neutral'})
        cfg = impact_cfg

        sym = str(symbol).upper()
        provider = str(brief.get('provider') or 'ai')
        provider_label = 'โหมดสำรอง (ตัวเลขล้วน)' if provider == 'fallback' else f'AI: {provider}'

        # Summary text
        summary_raw = str(brief.get('summary') or brief.get('reason') or '')
        summary_text = _CITATION_RE.sub(' ', summary_raw)
        summary_text = re.sub(r'\s{2,}', ' ', summary_text).strip()
        if len(summary_text) > 260:
            summary_text = summary_text[:259].rstrip() + '…'

        # Flash headlines (strip raw [n] citation markers, then filter out empty strings)
        flash = [
            cleaned
            for f in (brief.get('news_flash') or brief.get('news') or [])
            for cleaned in (re.sub(r'\s{2,}', ' ', _CITATION_RE.sub(' ', str(f))).strip(),)
            if cleaned
        ][:2]
        news_count = brief.get('news_count') or len(brief.get('news') or [])
        raw_count = brief.get('raw_count')
        news_header = 'ข่าวเด่น'
        if news_count:
            if raw_count and raw_count > news_count:
                news_header += f' (คัด {news_count} จากที่ดึงมา {raw_count} ข่าว)'
            else:
                news_header += f' (คัดจาก {news_count} ข่าวล่าสุด)'
        flash_rows = [
            {
                "type": "box",
                "layout": "horizontal",
                "spacing": "sm",
                "contents": [
                    {"type": "text", "text": "●", "size": "sm", "color": cfg['color'], "flex": 0},
                    {"type": "text", "text": f[:110], "size": "xs", "color": "#1E293B", "wrap": True, "flex": 1},
                ],
            }
            for f in flash
        ]
        if not flash_rows:
            flash_rows = [{"type": "text", "text": "ไม่มีข่าวสารล่าสุดในระบบ", "size": "xs", "color": "#94A3B8"}]

        # Categorized reasons: single clean category dot + label (no double bullets or misleading keyword tags)
        cats = brief.get('reasons') or brief.get('reason_categories') or {}
        cat_defs = [
            ('news', '[ข่าว]', cats.get('news') or [], '#15803D'),
            ('financials', '[งบ]', cats.get('financials') or [], '#1D4ED8'),
            ('stats', '[สถิติ]', cats.get('stats') or [], '#B45309'),
        ]
        reason_rows = []
        for _bucket, tag_label, items, color in cat_defs:
            cleaned_items = [
                t for t in (_clean_reason(i, max_len=180) for i in (items or []))
                if t and not _PLACEHOLDER_RE.search(t)
            ][:2]
            for item in cleaned_items:
                reason_rows.append({
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "sm",
                    "contents": [
                        {"type": "text", "text": "●", "size": "sm", "color": color, "flex": 0},
                        {"type": "text", "text": f"{tag_label} {item}", "size": "xs", "color": "#1E293B", "wrap": True, "flex": 1},
                    ],
                })

        raw_advice = brief.get('advice')
        if isinstance(raw_advice, dict):
            advice_list = raw_advice.get('reasons') or ([raw_advice.get('summary')] if raw_advice.get('summary') else [])
        elif isinstance(raw_advice, list):
            advice_list = raw_advice
        else:
            advice_list = []

        advice_clean_list: List[str] = []
        advice_rows = []
        for idx, a in enumerate(advice_list[:4], 1):
            advice_text = _clean_reason(a, max_len=220)
            if not advice_text:
                continue
            advice_clean_list.append(advice_text)
            advice_rows.append({
                "type": "box",
                "layout": "horizontal",
                "spacing": "sm",
                "contents": [
                    {"type": "text", "text": f"{idx}.", "size": "xs", "color": "#0F172A", "flex": 0, "weight": "bold"},
                    {"type": "text", "text": advice_text, "size": "xs", "color": "#1E293B", "wrap": True, "flex": 1},
                ],
            })
        if not advice_rows:
            advice_rows = [{"type": "text", "text": "ติดตามข่าวสารก่อนตัดสินใจ", "size": "xs", "color": "#475569"}]

        # Header context: asset class + horizon (e.g. "หุ้น · ลงทุนระยะยาว")
        asset_label = str(brief.get('asset_label') or 'หุ้น')
        horizon_label = str(brief.get('horizon_label') or 'ภาพรวมรายวัน')
        header_sub = f"{asset_label} · {horizon_label}"

        # Deterministic risk plan block (reference simulation from latest price — NOT a buy-now signal)
        risk_plan = brief.get('risk_plan') or {}
        risk_rows: List[Dict[str, Any]] = []
        if risk_plan.get('available'):
            e_disp = risk_plan.get('entry_display') or f"{risk_plan['entry']:,.2f}"
            sl_disp = risk_plan.get('stop_loss_display') or f"{risk_plan['stop_loss']:,.2f}"
            tp_disp = risk_plan.get('take_profit_display') or f"{risk_plan['take_profit']:,.2f}"
            risk_rows.append({
                "type": "text",
                "text": "แผนความเสี่ยงจำลอง (อ้างอิงราคาล่าสุด)",
                "size": "xs",
                "weight": "bold",
                "color": "#0F172A",
            })
            risk_rows.append({
                "type": "box",
                "layout": "horizontal",
                "margin": "sm",
                "contents": [
                    {
                        "type": "box",
                        "layout": "vertical",
                        "flex": 1,
                        "contents": [
                            {"type": "text", "text": "ราคาล่าสุด", "size": "xxs", "color": "#64748B"},
                            {"type": "text", "text": e_disp, "size": "sm", "weight": "bold", "color": "#0F172A"},
                        ],
                    },
                    {
                        "type": "box",
                        "layout": "vertical",
                        "flex": 1,
                        "contents": [
                            {"type": "text", "text": "จุดตัดขาดทุน", "size": "xxs", "color": "#64748B", "align": "center"},
                            {"type": "text", "text": sl_disp, "size": "sm", "weight": "bold", "color": "#B91C1C", "align": "center"},
                        ],
                    },
                    {
                        "type": "box",
                        "layout": "vertical",
                        "flex": 1,
                        "contents": [
                            {"type": "text", "text": "เป้าอ้างอิง", "size": "xxs", "color": "#64748B", "align": "end"},
                            {"type": "text", "text": tp_disp, "size": "sm", "weight": "bold", "color": "#15803D", "align": "end"},
                        ],
                    },
                ],
            })
            rr_line = f"R:R 1:{risk_plan['rr_ratio']:.2f} · เสี่ยง {risk_plan['risk_pct']:.1f}%/ไม้"
            units_disp = risk_plan.get('max_units_display')
            if units_disp is None and risk_plan.get('max_units') is not None:
                units_disp = f"{risk_plan['max_units']:,}"
            if units_disp is not None:
                rr_line += f" · สูงสุด {units_disp} หน่วย"
            else:
                rr_line += " · ตั้งงบใน Settings เพื่อคำนวณไม้"
            risk_rows.append({
                "type": "text",
                "text": rr_line,
                "size": "xxs",
                "color": "#475569",
                "wrap": True,
                "margin": "sm",
            })
            warning_text = str(brief.get('risk_warning') or risk_plan.get('note') or '').strip()
            if warning_text:
                risk_rows.append({
                    "type": "text",
                    "text": warning_text[:130],
                    "size": "xxs",
                    "color": "#64748B",
                    "wrap": True,
                    "margin": "xs",
                })

        # Prepare clipboard text (<= 950 characters for LINE clipboardText limit)
        clip_lines = [
            f"{sym} ({header_sub} | สถานะ: {impact_cfg['label']})",
            summary_text,
        ]
        if flash:
            clip_lines.append("\nข่าวเด่น:")
            clip_lines.extend(f"- {f}" for f in flash[:2])
        if advice_clean_list:
            clip_lines.append("\nแนวทาง:")
            clip_lines.extend(f"- {a}" for a in advice_clean_list[:3])
        if risk_plan.get('available'):
            e_disp = risk_plan.get('entry_display') or f"{risk_plan['entry']:,.2f}"
            sl_disp = risk_plan.get('stop_loss_display') or f"{risk_plan['stop_loss']:,.2f}"
            tp_disp = risk_plan.get('take_profit_display') or f"{risk_plan['take_profit']:,.2f}"
            clip_lines.append(
                f"\nแผนความเสี่ยงอ้างอิง: ราคาล่าสุด {e_disp} / ตัดขาดทุน {sl_disp} / เป้า {tp_disp} (R:R 1:{risk_plan['rr_ratio']:.2f})"
            )
        clipboard_text = "\n".join(clip_lines)[:950]

        body_contents = [
            # Header: symbol + asset/horizon + impact badge
            {
                "type": "box",
                "layout": "horizontal",
                "contents": [
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {"type": "text", "text": header_sub, "size": "xs", "color": "#64748B"},
                            {"type": "text", "text": sym, "weight": "bold", "size": "xl", "color": "#0F172A"},
                        ],
                        "flex": 1,
                    },
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {
                                "type": "text",
                                "text": impact_cfg['label'],
                                "size": "xs",
                                "weight": "bold",
                                "color": cfg['color'],
                                "align": "center",
                            }
                        ],
                        "backgroundColor": cfg['bg'],
                        "cornerRadius": "sm",
                        "paddingAll": "6px",
                        "flex": 0,
                    },
                ],
            },
            # Summary
            {
                "type": "text",
                "text": summary_text,
                "size": "xs",
                "color": "#1E293B",
                "wrap": True,
                "margin": "md",
            },
            {"type": "separator", "margin": "md"},
            # Top news flash
            {"type": "text", "text": news_header, "size": "sm", "weight": "bold", "color": "#0F172A", "margin": "md", "wrap": True},
            {
                "type": "box",
                "layout": "vertical",
                "margin": "sm",
                "spacing": "xs",
                "contents": flash_rows,
            },
            # Advice — clean numbered steps without misleading keyword badges
            {"type": "separator", "margin": "md"},
            {"type": "text", "text": "แนวทางปฏิบัติ:", "size": "sm", "weight": "bold", "color": "#0F172A", "margin": "md"},
            {
                "type": "box",
                "layout": "vertical",
                "margin": "sm",
                "spacing": "xs",
                "contents": (advice_rows if not reason_rows else advice_rows + [
                    {"type": "separator", "margin": "md"},
                    {"type": "text", "text": "เหตุผลแยกตามแหล่งข้อมูล:", "size": "sm", "weight": "bold", "color": "#0F172A", "margin": "sm"},
                    {"type": "box", "layout": "vertical", "margin": "sm", "spacing": "sm", "contents": reason_rows},
                ]),
            },
            # Risk management block (deterministic)
            *(
                [
                    {"type": "separator", "margin": "md"},
                    {
                        "type": "box",
                        "layout": "vertical",
                        "margin": "sm",
                        "backgroundColor": "#F8FAFC",
                        "cornerRadius": "sm",
                        "paddingAll": "8px",
                        "contents": risk_rows,
                    },
                ]
                if risk_rows
                else []
            ),
            # Disclaimer (disclose fallback mode honestly; omit generic AI branding)
            {"type": "separator", "margin": "md"},
            {
                "type": "text",
                "text": (
                    f"{brief.get('disclaimer') or 'ข้อมูลเพื่อการศึกษาและประกอบการพิจารณา ไม่ใช่คำแนะนำการลงทุน'}"
                    + (f" ({provider_label})" if provider == 'fallback' else '')
                ),
                "size": "xxs",
                "color": "#94A3B8",
                "wrap": True,
                "align": "center",
                "margin": "sm",
            },
        ]

        footer_contents = {
            "type": "box",
            "layout": "vertical",
            "spacing": "xs",
            "contents": [
                {
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "xs",
                    "contents": [
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "color": "#F1F5F9",
                            "action": {"type": "postback", "label": "งบ & ตัวชี้วัด", "data": f"action=financials&symbol={sym}"},
                        },
                        {
                            "type": "button",
                            "style": "secondary",
                            "height": "sm",
                            "color": "#F1F5F9",
                            "action": {"type": "postback", "label": "ข่าวต้นฉบับ", "data": f"action=news&symbol={sym}"},
                        },
                    ],
                },
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#0F172A",
                    "height": "sm",
                    "action": {
                        "type": "clipboard",
                        "label": "คัดลอกสรุป",
                        "clipboardText": clipboard_text,
                    },
                },
            ],
        }

        return {
            "type": "bubble",
            "size": "mega",
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": body_contents,
            },
            "footer": footer_contents,
        }

    @classmethod
    def render_financials_card(
        cls,
        symbol: str,
        snapshot: Optional[Any] = None,
        fin_data: Optional[Dict[str, Any]] = None,
        report: Optional[Dict[str, Any]] = None,
        chart_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """In-depth financial & technical analysis card with sparkline chart and single Copy button."""
        from analysis.financial_ratios import compute_ratios, build_financial_reasoning
        from analysis.indicators import infer_trend

        sym = str(symbol).upper()
        if snapshot is not None:
            price = float(snapshot.price or 0.0)
            technicals = snapshot.technicals or {}
            pe = snapshot.pe_ratio
            div_yield = snapshot.div_yield
            history = snapshot.history or []
            outlook = infer_trend(price, technicals)
            updated_at = str(snapshot.collected_at)[:19].replace('T', ' ')
        elif report is not None:
            metrics = report.get('metrics', {})
            price = float(metrics.get('price') or report.get('price') or 0.0)
            technicals = report.get('technicals') or metrics.get('technicals') or {}
            pe = metrics.get('pe_ratio')
            div_yield = metrics.get('div_yield')
            history = report.get('history') or []
            outlook = report.get('signal') or 'Neutral'
            updated_at = report.get('updated_at') or 'ล่าสุด'
        else:
            price, technicals, pe, div_yield, history, outlook, updated_at = 0.0, {}, None, None, [], 'Neutral', 'ล่าสุด'

        cfg = cls.OUTLOOK_CONFIG.get(outlook, cls.OUTLOOK_CONFIG['Neutral'])
        currency = "฿" if sym.endswith('.BK') else "$"
        price_str = f"{currency} {price:,.2f}" if price else "-"

        # Sparkline chart
        if not chart_url and len(history) >= 2:
            chart_url = ChartService.generate_sparkline_url(history, trend=outlook)

        # Key metrics row
        pe_str = f"{float(pe):.1f}x" if pe not in (None, 'N/A', '-', 0) else "-"
        yield_str = f"{float(div_yield):.1f}%" if div_yield not in (None, 'N/A', '-', 0) else "-"
        rsi_str = str(technicals.get('rsi') or "-")
        vol_str = str(technicals.get('volatility') or "-")

        body_contents = [
            # Header
            {
                "type": "box",
                "layout": "horizontal",
                "contents": [
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {"type": "text", "text": "ข้อมูลงบการเงินและเทคนิคอล", "size": "xxs", "color": "#6B7280"},
                            {"type": "text", "text": sym, "weight": "bold", "size": "xl", "color": "#111827"},
                            {"type": "text", "text": f"อัปเดต: {updated_at}", "size": "xxs", "color": "#9CA3AF"},
                        ],
                        "flex": 1,
                    },
                    {
                        "type": "box",
                        "layout": "vertical",
                        "contents": [
                            {
                                "type": "text",
                                "text": f"● {cfg['text']}",
                                "size": "xxs",
                                "weight": "bold",
                                "color": cfg['color'],
                                "align": "center",
                            }
                        ],
                        "backgroundColor": cfg['bg'],
                        "cornerRadius": "md",
                        "paddingAll": "6px",
                        "flex": 0,
                    },
                ],
            },
            # Price
            {
                "type": "box",
                "layout": "horizontal",
                "margin": "md",
                "contents": [
                    {"type": "text", "text": price_str, "size": "xxl", "weight": "bold", "color": "#111827"},
                ],
            },
            {"type": "separator", "margin": "md"},
        ]

        if chart_url:
            body_contents.extend([
                {
                    "type": "box",
                    "layout": "vertical",
                    "margin": "sm",
                    "contents": [
                        {"type": "text", "text": "กราฟแนวโน้มราคา 30 วัน", "size": "xxs", "color": "#6B7280", "align": "center"},
                        {
                            "type": "image",
                            "url": chart_url,
                            "size": "full",
                            "aspectRatio": "2:1",
                            "aspectMode": "fit",
                            "margin": "xs",
                        },
                    ],
                },
                {"type": "separator", "margin": "sm"},
            ])

        # Metrics grid
        body_contents.append({
            "type": "box",
            "layout": "horizontal",
            "margin": "md",
            "contents": [
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "P/E", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": pe_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "Dividend", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": yield_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "RSI(14)", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": rsi_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
                {
                    "type": "box",
                    "layout": "vertical",
                    "contents": [
                        {"type": "text", "text": "Volatility", "size": "xxs", "color": "#9CA3AF"},
                        {"type": "text", "text": vol_str, "size": "xs", "weight": "bold", "color": "#1F2937"},
                    ],
                },
            ],
        })

        # Financial statement ratios reasoning
        raw = (fin_data or {}).get('raw') or {}
        fin_reasoning: List[str] = []
        if raw:
            ratios = compute_ratios(raw)
            fin_reasoning = build_financial_reasoning(raw, ratios, price)
        if fin_reasoning:
            body_contents.append({"type": "separator", "margin": "md"})
            body_contents.append({
                "type": "text",
                "text": "วิเคราะห์อัตราส่วนงบการเงินล่าสุด:",
                "size": "xs", "weight": "bold", "color": "#1D4ED8", "margin": "md",
            })
            fin_rows = []
            for line in fin_reasoning[:4]:
                fin_rows.append({
                    "type": "box",
                    "layout": "horizontal",
                    "spacing": "xs",
                    "contents": [
                        {"type": "text", "text": "•", "size": "xs", "color": "#1D4ED8", "flex": 0},
                        {"type": "text", "text": line, "size": "xs", "color": "#333333", "wrap": True, "flex": 1},
                    ],
                })
            body_contents.append({
                "type": "box", "layout": "vertical", "margin": "xs", "spacing": "xs", "contents": fin_rows,
            })

        # Technical indicators breakdown
        indicator_sections = build_indicator_sections(technicals, price)
        if indicator_sections:
            body_contents.append({"type": "separator", "margin": "md"})
            body_contents.append({
                "type": "text",
                "text": "บทวิเคราะห์เชิงเทคนิค (แยกตามช่วงเวลา):",
                "size": "xs", "weight": "bold", "color": "#374151", "margin": "md",
            })
            for sec in indicator_sections:
                body_contents.append({
                    "type": "text", "text": sec['title'],
                    "size": "xs", "weight": "bold", "color": "#1D4ED8", "margin": "md",
                })
                sec_rows = []
                for line in sec['lines']:
                    sec_rows.append({
                        "type": "box",
                        "layout": "vertical",
                        "margin": "xs",
                        "contents": [
                            {
                                "type": "text",
                                "text": f"• {line['label']}: {line['value']} {line['emoji']}",
                                "size": "xs", "weight": "bold", "color": "#1F2937", "wrap": True,
                            },
                            {
                                "type": "text",
                                "text": f"{line['tone_label']} — {line['explain']}",
                                "size": "xxs", "color": "#6B7280", "wrap": True, "margin": "xs",
                                "offsetStart": "12px",
                            },
                        ],
                    })
                body_contents.append({
                    "type": "box", "layout": "vertical", "margin": "xs", "spacing": "xs", "contents": sec_rows,
                })

        # Disclaimer
        body_contents.extend([
            {"type": "separator", "margin": "md"},
            {
                "type": "text",
                "text": "ข้อมูลนี้เป็นข้อมูลประกอบการตัดสินใจ ไม่ใช่คำแนะนำการลงทุนเฉพาะบุคคล",
                "size": "xxs",
                "color": "#9CA3AF",
                "wrap": True,
                "margin": "sm",
                "align": "center",
            },
        ])

        # Prepare clipboard text for AI prompting
        copy_lines = [
            f"ข้อมูลวิเคราะห์งบการเงินและเทคนิคอล {sym} (ราคา: {price_str}, สถานะ: {outlook})",
            f"P/E: {pe_str} | Div Yield: {yield_str} | RSI(14): {rsi_str} | ความผันผวน: {vol_str}",
        ]
        if fin_reasoning:
            copy_lines.append("\nวิเคราะห์อัตราส่วนงบการเงิน:")
            copy_lines.extend(f"• {line}" for line in fin_reasoning[:4])
        if indicator_sections:
            copy_lines.append("\nสัญญาณเทคนิคอล:")
            for sec in indicator_sections[:2]:
                for l in sec.get('lines', [])[:2]:
                    copy_lines.append(f"• {l['label']}: {l['value']} ({l['explain']})")
        clipboard_text = "\n".join(copy_lines)[:950]

        # Footer has ONLY ONE button: Copy
        footer_contents = {
            "type": "box",
            "layout": "vertical",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#1F2937",
                    "height": "sm",
                    "action": {
                        "type": "clipboard",
                        "label": "📋 คัดลอกข้อมูลวิเคราะห์",
                        "clipboardText": clipboard_text,
                    },
                }
            ],
        }

        return {
            "type": "bubble",
            "size": "mega",
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": body_contents,
            },
            "footer": footer_contents,
        }

    @classmethod
    def render_daily_digest_card(
        cls,
        summary_text: str,
        attention_count: int,
        top_stocks: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Create a daily digest card with market summary, stocks needing attention, and top 3 stocks."""
        stock_rows = []
        for item in top_stocks[:3]:
            sym = str(item.get('symbol', '')).upper()
            price = item.get('price', '-')
            outlook = item.get('outlook', 'Neutral')
            cfg = cls.OUTLOOK_CONFIG.get(outlook, cls.OUTLOOK_CONFIG['Neutral'])

            stock_rows.append({
                "type": "box",
                "layout": "vertical",
                "margin": "sm",
                "contents": [
                    {
                        "type": "box",
                        "layout": "horizontal",
                        "contents": [
                            {"type": "text", "text": sym, "size": "sm", "weight": "bold", "color": "#1F2937", "flex": 2},
                            {"type": "text", "text": f"{price}", "size": "sm", "color": "#4B5563", "flex": 2},
                            {
                                "type": "text",
                                "text": f"● {outlook}",
                                "size": "xxs",
                                "weight": "bold",
                                "color": cfg['color'],
                                "align": "end",
                                "flex": 2,
                            },
                        ],
                    },
                ],
            })
            # One-line evidence under each stock (news -> financials -> stats)
            reason = _clean_reason(item.get('reason'))
            if reason and not _PLACEHOLDER_RE.search(reason) and not _REDUNDANT_STATS_RE.match(reason):
                digest_tag = _BUCKET_TAGS.get(str(item.get('reason_bucket') or ''), '')
                digest_line = f"{digest_tag} {reason}" if digest_tag else reason
                stock_rows.append({
                    "type": "text",
                    "text": f"↳ {digest_line[:110]}{'…' if len(digest_line) > 110 else ''}",
                    "size": "xxs",
                    "color": "#6B7280",
                    "wrap": True,
                    "margin": "xs",
                    "offsetStart": "12px",
                })

        if not stock_rows:
            stock_rows = [{"type": "text", "text": "ไม่มีหุ้นใน Watchlist ของคุณ", "size": "xs", "color": "#9CA3AF"}]

        return {
            "type": "bubble",
            "size": "mega",
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {
                        "type": "text",
                        "text": "สรุปภาวะตลาดรายวัน (Daily Digest)",
                        "weight": "bold",
                        "size": "lg",
                        "color": "#111827",
                    },
                    {"type": "separator", "margin": "md"},
                    {
                        "type": "text",
                        "text": summary_text or "ภาพรวมตลาดและข้อมูลหุ้นในพอร์ตโฟลิโอของคุณประจำวัน",
                        "size": "xs",
                        "color": "#4B5563",
                        "wrap": True,
                        "margin": "md",
                    },
                    {
                        "type": "box",
                        "layout": "horizontal",
                        "margin": "md",
                        "backgroundColor": "#FFF8E1" if attention_count > 0 else "#E8F5E9",
                        "cornerRadius": "md",
                        "paddingAll": "8px",
                        "contents": [
                            {
                                "type": "text",
                                "text": f"● หุ้นที่ต้องจับตาเป็นพิเศษ: {attention_count} ตัว",
                                "size": "xs",
                                "weight": "bold",
                                "color": "#8A6100" if attention_count > 0 else "#16803C",
                            }
                        ],
                    },
                    {"type": "separator", "margin": "md"},
                    {"type": "text", "text": "หุ้นใน Watchlist ของคุณ:", "size": "xs", "weight": "bold", "color": "#374151", "margin": "md"},
                    {
                        "type": "box",
                        "layout": "vertical",
                        "margin": "sm",
                        "contents": stock_rows,
                    },
                    {"type": "separator", "margin": "md"},
                    {
                        "type": "text",
                        "text": "ข้อมูลเพื่อการศึกษาและประกอบการตัดสินใจ ไม่ใช่คำแนะนำการลงทุน",
                        "size": "xxs",
                        "color": "#9CA3AF",
                        "align": "center",
                        "margin": "sm",
                    },
                ],
            },
            "footer": {
                "type": "box",
                "layout": "horizontal",
                "spacing": "sm",
                "contents": [
                    {
                        "type": "button",
                        "style": "primary",
                        "color": "#16803C",
                        "height": "sm",
                        "action": {"type": "postback", "label": "ดูรายงานทั้งหมด", "data": "action=get_report"},
                    },
                    {
                        "type": "button",
                        "style": "secondary",
                        "height": "sm",
                        "action": {"type": "postback", "label": "รายการหุ้น", "data": "action=view_watchlist"},
                    },
                ],
            },
        }

    @classmethod
    def render_glossary_card(cls) -> Dict[str, Any]:
        """Beginner glossary bubble ("📖 คำศัพท์") — one entry per term with
        what it is / how to read it / why it matters. Static content, no LLM."""
        entries = []
        for item in GLOSSARY:
            entries.append({
                "type": "box",
                "layout": "vertical",
                "margin": "md",
                "contents": [
                    {"type": "text", "text": f"{item['term']}", "size": "sm", "weight": "bold", "color": "#1D4ED8", "wrap": True},
                    {"type": "text", "text": f"คืออะไร: {item['what']}", "size": "xxs", "color": "#374151", "wrap": True, "margin": "xs"},
                    {"type": "text", "text": f"อ่านยังไง: {item['how']}", "size": "xxs", "color": "#374151", "wrap": True, "margin": "xs"},
                    {"type": "text", "text": f"สำคัญยังไง: {item['why']}", "size": "xxs", "color": "#6B7280", "wrap": True, "margin": "xs"},
                ],
            })

        return {
            "type": "bubble",
            "size": "mega",
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {"type": "text", "text": "📖 คำศัพท์สำหรับมือใหม่", "weight": "bold", "size": "lg", "color": "#111827"},
                    {"type": "text", "text": "อธิบายตัวชี้วัดทุกตัวที่ใช้ในรายงาน — กดดูครั้งเดียวใช้ได้ตลอด", "size": "xxs", "color": "#6B7280", "wrap": True, "margin": "xs"},
                    {"type": "separator", "margin": "md"},
                    *entries,
                    {"type": "separator", "margin": "md"},
                    {
                        "type": "text",
                        "text": "ตัวชี้วัดทางเทคนิคดูจากข้อมูลในอดีต ไม่รับประกันทิศทางราคาในอนาคต",
                        "size": "xxs", "color": "#9CA3AF", "wrap": True, "align": "center", "margin": "sm",
                    },
                ],
            },
        }

    @staticmethod
    def render_glossary_text() -> str:
        """Plain-text glossary fallback when Flex is rejected."""
        lines = ["📖 คำศัพท์สำหรับมือใหม่"]
        for item in GLOSSARY:
            lines.append(f"\n• {item['term']}")
            lines.append(f"  คืออะไร: {item['what']}")
            lines.append(f"  อ่านยังไง: {item['how']}")
        lines.append("\nตัวชี้วัดดูจากอดีต ไม่รับประกันทิศทางราคาอนาคต")
        return "\n".join(lines)

    @staticmethod
    def render_daily_digest_text(summary_text: str, collected_reports: List[Dict[str, Any]]) -> str:
        """Plain-text digest used as the last-resort fallback when the Flex
        payload is rejected by the LINE API — the user must never get silence."""
        lines = [f"📊 {summary_text}", ""]
        for r in collected_reports[:3]:
            sym = str(r.get('symbol', '')).upper()
            price = r.get('metrics', {}).get('price', '-')
            advice = r.get('advice') if isinstance(r.get('advice'), dict) else {}
            outlook = r.get('signal') or r.get('impact') or advice.get('outlook') or 'Neutral'
            lines.append(f"• {sym} @ {price} — {outlook}")
            rcats = r.get('reason_categories') or {}
            bucket = next((b for b in ('news', 'financials', 'stats') if rcats.get(b)), None)
            reason = (rcats.get(bucket) or [''])[0] if bucket else ''
            if reason:
                tag = _BUCKET_TAGS.get(bucket, '')
                lines.append(f"  ↳ {tag + ' ' if tag else ''}{reason}")
        lines.append("")
        lines.append("(แสดงแบบข้อความธรรมดา — การ์ดเต็มใช้ไม่ได้ชั่วคราว)")
        return "\n".join(lines)
