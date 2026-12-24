"""Asset-class investment framework and deterministic risk-management math.

Encodes the investment planning principles across asset classes (Stock, Gold,
Forex, BTC, Altcoin) and investment horizons (Short-term trader vs Long-term
investor) as a structured domain registry, keeping business logic pure and
testable without scattered conditionals.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

_GOLD_SYMBOLS = {
    'GC=F', 'XAUUSD=X', 'XAUUSD', 'GOLD', 'GLD', 'IAU', 'SGOL', 'XAU',
}

_BTC_SYMBOLS = {
    'BTC-USD', 'BTC-THB', 'BTCUSD', 'BTCTHB', 'BTC', 'IBIT', 'FBTC', 'GBTC',
}

_ALTCOIN_BASES = {
    'ETH', 'SOL', 'XRP', 'BNB', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK',
    'MATIC', 'POL', 'SUI', 'TON', 'NEAR', 'ARB', 'OP', 'LTC', 'UNI', 'ATOM',
}

ASSET_CLASS_LABELS: Dict[str, str] = {
    'stock': 'หุ้น',
    'gold': 'ทองคำ',
    'forex': 'Forex',
    'btc': 'Bitcoin',
    'altcoin': 'Altcoin',
}

HORIZON_LABELS: Dict[str, str] = {
    'long_term': 'ลงทุนระยะยาว',
    'short_term': 'เทรดระยะสั้น',
    'balanced': 'ระยะกลาง (ผสม)',
}

_RISK_PCT_BY_APPETITE: Dict[str, float] = {
    'low': 1.0,
    'medium': 1.5,
    'high': 2.0,
}

# Domain registry: core question, key variables, daily focus, and special warnings.
_FRAMEWORK_REGISTRY: Dict[str, Dict[str, Any]] = {
    'stock:long_term': {
        'core_question': 'ธุรกิจนี้ดีไหม และราคาตอนนี้คุ้มค่าเมื่อเทียบกับการเติบโตหรือไม่',
        'focus_pillars': [
            'ธุรกิจและข้อได้เปรียบ: แหล่งรายได้ซ้ำ, อำนาจตั้งราคา, คุณภาพผู้บริหาร',
            'งบการเงิน: การเติบโตรายได้/กำไร, หนี้สิน (D/E), กระแสเงินสด (FCF), ROE, คุณภาพกำไรและ dilution',
            'มูลค่า: P/E, P/BV, ปันผล เทียบกับอดีตและคู่แข่งในกลุ่มเดียวกัน',
            'อุตสาหกรรมและข่าวเปลี่ยนอนาคต: ดอกเบี้ย, เงินเฟ้อ, กฎหมาย, การขยายกิจการหรือคดีความ',
        ],
        'news_keywords': 'earnings guidance revenue moat acquisition regulation',
        'risk_warning': 'ระวังกับดัก P/E ต่ำจากกำไรพิเศษครั้งเดียว และตรวจสอบการกระจายความเสี่ยงในพอร์ต',
    },
    'stock:short_term': {
        'core_question': 'ราคาจะไปทางไหนในระยะสั้น และจุดเข้า-ตัดขาดทุน-ทำกำไรอยู่ตรงไหน',
        'focus_pillars': [
            'กราฟและแนวโน้ม: โครงสร้างขาขึ้น/ลง, แนวรับ-แนวต้าน, breakout, EMA/SMA, RSI, MACD',
            'วอลุ่มและเงินไหล: ปริมาณซื้อขายยืนยันการทะลุกรอบ, OBV และแรงซื้อสถาบัน/ต่างชาติ',
            'ข่าวกระตุ้นราคารายวัน: ประกาศงบ, วันขึ้น XD, เพิ่มทุน, ข่าวลือ และอารมณ์ตลาด',
            'จัดการความเสี่ยง: จุดตัดขาดทุน (Stop-Loss), เป้าทำกำไร (Take-Profit), R:R และขนาดไม้',
        ],
        'news_keywords': 'earnings catalyst breakout volume analyst upgrade downgrade',
        'risk_warning': 'เช็กปฏิทินงบและวัน XD ก่อนเข้าเทรด และระวังไล่ราคาตอนอารมณ์ตลาดโลภสุด',
    },
    'stock:balanced': {
        'core_question': 'พื้นฐานยังแข็งแรงไหม และจังหวะราคาตอนนี้ได้เปรียบหรือไม่',
        'focus_pillars': [
            'พื้นฐานและมูลค่า: รายได้/กำไร, D/E, ROE, P/E และปันผล',
            'จังหวะราคา: แนวโน้ม SMA/EMA, แนวรับ-แนวต้าน, RSI, MACD และวอลุ่ม',
            'ข่าวเด่นรายวัน: ปัจจัยที่กระทบทั้งระยะสั้นและแนวโน้มธุรกิจ',
            'จัดการความเสี่ยง: กำหนดจุดตัดขาดทุนและขนาดเงินต่อไม้ให้คุมความเสี่ยงได้',
        ],
        'news_keywords': 'earnings outlook news technical',
        'risk_warning': 'ไม่ควรซื้อไม้เดียวเต็มพอร์ต และควรเผื่อต้นทุนค่าธรรมเนียม/ความผันผวน',
    },
    'gold': {
        'core_question': 'ปัจจัยมหภาค (ดอกเบี้ยสหรัฐ ดอลลาร์ เงินเฟ้อ วิกฤต) หนุนหรือกดดันทองคำวันนี้',
        'focus_pillars': [
            'ดอกเบี้ยสหรัฐ (โดยเฉพาะ Real Yield): ดอกเบี้ยลงมักหนุนทองคำเพราะทองไม่จ่ายดอกเบี้ย',
            'ค่าเงินดอลลาร์ (DXY): ดอลลาร์แข็งมักกดราคาทองคำโลก',
            'เงินเฟ้อ วิกฤต และธนาคารกลาง: ความเสี่ยงภูมิรัฐศาสตร์และแรงซื้อสะสมของธนาคารกลาง',
            'ค่าเงินบาท (USD/THB): สำหรับทองไทย แม้ทองโลกนิ่งแต่บาทอ่อนราคาทองไทยก็ขึ้นได้',
        ],
        'news_keywords': 'gold price Fed interest rate real yield DXY dollar inflation central bank',
        'risk_warning': 'ทองแท่ง กองทุนทอง และฟิวเจอร์สมีต้นทุนและเลเวอเรจต่างกัน ควรคุมขนาดไม้ตามความเสี่ยง',
    },
    'forex': {
        'core_question': 'เศรษฐกิจและทิศทางดอกเบี้ยของสองสกุลเงินฝั่งไหนได้เปรียบ และมีเหตุการณ์อะไรวันนี้',
        'focus_pillars': [
            'ส่วนต่างดอกเบี้ยและท่าทีธนาคารกลาง: Fed, BoJ, ECB, ธปท. (BoT)',
            'ตัวเลขเศรษฐกิจ: เงินเฟ้อ (CPI), การจ้างงาน (NFP), GDP, ดุลการค้าและการท่องเที่ยว',
            'การเมืองและการแทรกแซง: ความเสี่ยงการเมืองและโอกาสที่ธนาคารกลางเข้าแทรกแซงค่าเงิน',
            'ช่วงเวลาและต้นทุน: ความผันผวนช่วงตลาดลอนดอน/นิวยอร์ก, spread, swap และ leverage',
        ],
        'news_keywords': 'central bank interest rate CPI inflation GDP currency intervention',
        'risk_warning': 'Leverage สูงทำให้พอร์ตเสียหายเร็วมาก และในไทยควรตรวจสอบใบอนุญาตผู้ให้บริการก่อนโอนเงิน',
    },
    'btc': {
        'core_question': 'สภาพคล่องโลก กระแสเงิน ETF และโครงสร้างราคาหนุน Bitcoin หรือกำลังเสี่ยงย่อตัว',
        'focus_pillars': [
            'สภาพคล่องและดอกเบี้ยโลก: ทิศทางดอกเบี้ย Fed และสภาพคล่องระบบการเงิน',
            'กระแสเงิน ETF และกฎระเบียบ: เงินไหลเข้า-ออก Spot ETF และข่าวกฎหมายคริปโต',
            'อุปทานและ On-chain: วงจร Halving, ปริมาณเหรียญไหลเข้า-ออกกระดานเทรด',
            'ตลาดฟิวเจอร์สและความเสี่ยง: การสะสม leverage ที่อาจทำให้เกิด liquidation เป็นทอดๆ',
        ],
        'news_keywords': 'Bitcoin BTC ETF flow Fed liquidity crypto regulation on-chain',
        'risk_warning': 'ระวังความเสี่ยง leverage ในตลาดฟิวเจอร์ส และการเก็บรักษาเหรียญ (exchange vs self-custody)',
    },
    'altcoin': {
        'core_question': 'ทิศทาง BTC หนุนหรือไม่ และโปรเจกต์มีการใช้งานจริงคุ้มความเสี่ยงสูงกว่าตลาดไหม',
        'focus_pillars': [
            'ทิศทาง BTC: เมื่อ BTC ผันผวนหรือร่วงแรง Altcoin มักเหวี่ยงแรงกว่ามาก',
            'การใช้งานและรายได้จริง: มีผู้ใช้จริงและรายได้ค่าธรรมเนียม (protocol fees) หรือไม่',
            'Tokenomics และ FDV: สัดส่วนเหรียญที่ถือโดยไม่กี่กระเป๋า กำหนดปลดล็อกเหรียญ และ FDV เทียบ Market Cap',
            'ความปลอดภัยและสภาพคล่อง: ความเสี่ยงถูกแฮก, สภาพคล่องต่ำ, หรือความเสี่ยง stablecoin หลุดตรึง',
        ],
        'news_keywords': 'crypto token unlock TVL protocol fees hack liquidity Bitcoin',
        'risk_warning': 'Altcoin เสี่ยงสูงกว่าหุ้นและ BTC ควรจำกัดสัดส่วนพอร์ตและตรวจสอบสภาพคล่องก่อนเทรด',
    },
}


def detect_asset_class(symbol: str) -> str:
    """Classify a market symbol into stock, gold, forex, btc, or altcoin."""
    clean = (symbol or '').upper().strip()
    if not clean:
        return 'stock'
    if clean in _GOLD_SYMBOLS or clean.startswith('XAU'):
        return 'gold'
    if clean in _BTC_SYMBOLS or clean.startswith('BTC-'):
        return 'btc'
    if clean.endswith('=X'):
        return 'forex'
    if '-' in clean:
        base, quote = clean.split('-', 1)
        if quote in ('USD', 'USDT', 'THB', 'EUR', 'BTC') and base in _ALTCOIN_BASES:
            return 'altcoin'
    if len(clean) == 6 and clean[:3] in ('USD', 'EUR', 'GBP', 'JPY', 'AUD', 'CHF', 'CAD') and clean[3:] in (
        'THB', 'JPY', 'USD', 'EUR', 'GBP', 'CHF', 'AUD', 'CAD',
    ):
        return 'forex'
    return 'stock'


def resolve_horizon(profile: Optional[Dict[str, Any]]) -> str:
    """Map user profile investment_goal/core_strategy to short_term, long_term, or balanced."""
    prof = profile or {}
    goal = str(prof.get('investment_goal') or prof.get('goal') or 'Medium').strip().lower()
    strategy = str(prof.get('core_strategy') or prof.get('strategy') or '').strip().lower()
    if goal == 'short' or strategy == 'technical':
        return 'short_term'
    if goal == 'long' or strategy in ('value', 'dividend', 'dca'):
        return 'long_term'
    return 'balanced'


def get_framework_spec(symbol: str, profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return the structured investment framework for a symbol and user profile."""
    asset_class = detect_asset_class(symbol)
    horizon = resolve_horizon(profile)
    key = f'stock:{horizon}' if asset_class == 'stock' else asset_class
    spec = dict(_FRAMEWORK_REGISTRY[key])
    spec['asset_class'] = asset_class
    spec['asset_label'] = ASSET_CLASS_LABELS[asset_class]
    spec['horizon'] = horizon
    spec['horizon_label'] = HORIZON_LABELS[horizon]
    return spec


def _to_float(val: Any) -> Optional[float]:
    if val in (None, '', '-', 'N/A'):
        return None
    try:
        f = float(str(val).replace(',', '').replace('%', '').strip())
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def compute_risk_plan(
    price: Any,
    technicals: Optional[Dict[str, Any]] = None,
    profile: Optional[Dict[str, Any]] = None,
    asset_class: str = 'stock',
) -> Dict[str, Any]:
    """Deterministically compute Entry, Stop-Loss, Take-Profit, R:R, and Position Size.

    Follows the 1-2% portfolio risk rule:
      max_loss = portfolio_budget * (risk_pct / 100)
      max_units = max_loss / (entry - stop_loss) (integer for stocks, fractional for crypto/gold/forex)
    Never invents a budget when the user has not configured one.
    """
    entry = _to_float(price)
    if entry is None or entry <= 0:
        return {'available': False}

    dec = 4 if entry < 2.0 else 2
    allow_fractional = asset_class in ('btc', 'altcoin', 'gold', 'forex')
    tech = technicals or {}
    prof = profile or {}

    risk_appetite = str(prof.get('risk_appetite') or prof.get('risk') or 'Medium').strip().lower()
    risk_pct = _to_float(prof.get('risk_per_trade_pct'))
    if risk_pct is None or risk_pct <= 0 or risk_pct > 5.0:
        risk_pct = _RISK_PCT_BY_APPETITE.get(risk_appetite, 1.5)

    budget = _to_float(prof.get('portfolio_budget')) or 0.0

    # Derive stop-loss from 30d support if sensible (1.5% - 15% below entry),
    # otherwise use a volatility-calibrated fallback (3% - 8% below entry).
    support = _to_float(tech.get('support'))
    resistance = _to_float(tech.get('resistance'))
    vol_pct = _to_float(tech.get('volatility'))

    stop_source = 'แนวรับ 30 วัน'
    if support and 0.015 <= (entry - support) / entry <= 0.15:
        stop_loss = round(support, dec)
    else:
        fallback_pct = 0.05
        if vol_pct is not None:
            fallback_pct = min(0.08, max(0.03, (vol_pct / 100.0) / 8.0))
        stop_loss = round(entry * (1.0 - fallback_pct), dec)
        stop_source = f'ตัดขาดทุน -{fallback_pct * 100:.1f}%'

    risk_per_unit = round(entry - stop_loss, max(dec, 4))
    if risk_per_unit <= 0:
        stop_loss = round(entry * 0.95, dec)
        risk_per_unit = round(entry - stop_loss, max(dec, 4))
        stop_source = 'ตัดขาดทุน -5.0%'

    # Derive take-profit from 30d resistance if it gives >= 1.2 R:R, else 2:1 R:R target
    target_source = 'แนวต้าน 30 วัน'
    if resistance and resistance > entry and (resistance - entry) / risk_per_unit >= 1.2:
        take_profit = round(resistance, dec)
    else:
        take_profit = round(entry + (risk_per_unit * 2.0), dec)
        target_source = 'เป้า R:R 1:2'

    reward_per_unit = round(take_profit - entry, max(dec, 4))
    rr_ratio = round(reward_per_unit / risk_per_unit, 2) if risk_per_unit > 0 else 0.0

    entry_r = round(entry, dec)
    plan: Dict[str, Any] = {
        'available': True,
        'decimals': dec,
        'entry': entry_r,
        'stop_loss': stop_loss,
        'stop_source': stop_source,
        'take_profit': take_profit,
        'target_source': target_source,
        'entry_display': f"{entry_r:,.{dec}f}",
        'stop_loss_display': f"{stop_loss:,.{dec}f}",
        'take_profit_display': f"{take_profit:,.{dec}f}",
        'risk_per_unit': round(risk_per_unit, max(dec, 4)),
        'rr_ratio': rr_ratio,
        'risk_pct': risk_pct,
        'portfolio_budget': budget,
        'max_loss_amount': None,
        'max_units': None,
        'max_units_display': None,
        'position_value': None,
        'note': 'ยังไม่รวมค่าธรรมเนียม สเปรด และความเสี่ยงราคาเปิดกระโดดข้ามจุดตัดขาดทุน',
    }

    if budget > 0:
        max_loss = round(budget * (risk_pct / 100.0), 2)
        raw_units = (max_loss / risk_per_unit) if risk_per_unit > 0 else 0.0
        # Cap position value so it never exceeds total portfolio budget
        if raw_units * entry > budget:
            raw_units = budget / entry
        if allow_fractional:
            max_units: Any = round(raw_units, 4)
            units_disp = f"{max_units:,.4f}".rstrip('0').rstrip('.')
        else:
            max_units = int(math.floor(raw_units))
            units_disp = f"{max_units:,}"
        plan['max_loss_amount'] = max_loss
        plan['max_units'] = max_units
        plan['max_units_display'] = units_disp
        plan['position_value'] = round(float(max_units) * entry, 2)

    return plan
