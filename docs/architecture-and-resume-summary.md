# SM Stock AI Agent — Architecture, New Logic, Caching, Bug Fixes & Resume Summary

> **Updated:** 2026-12-24 | **Branch:** `improve` (deployed on `main` / GCP Cloud Run `asia-southeast1`)
> เอกสารสรุปเชิงลึกของ Logic ใหม่, Tech Stack, ระบบ Global Cache, บั๊กสำคัญที่แก้แล้ว และตัวอย่าง Bullet สำหรับเขียน Resume / เตรียมสัมภาษณ์

---

## 1. ภาพรวมสถาปัตยกรรม (End-to-End Flow)

```mermaid
flowchart LR
    U[LINE User / Web / Discord] -->|Webhook| CR[Cloud Run Flask + Gunicorn]
    CS[Cloud Scheduler 0 * * * *] -->|POST /cron/trigger sync=True| CR
    CR --> D[Dispatcher: Asia/Bangkok]
    D -->|Query due schedules| FS[(Firestore: agent-stocks)]
    D --> S[process_stock_list]
    S --> MS[MarketSnapshotService]
    MS -->|15m cache| FS
    MS --> YF[Yahoo / Settrade / Relay]
    MS --> FH[Finnhub News: 2h cache]
    MS --> RSS[Google News RSS: asset-aware]
    S --> NA[analyze_news]
    NA --> IF[Investment Framework & Risk Math]
    NA --> FR[FRED Macro API: 24h cache]
    NA --> CG[CoinGecko Demo + DefiLlama: 6h cache]
    NA --> LLM[Multi-Provider LLM Failover Router]
    NA --> R[LineReportRenderer: Anti-Slop Flex UI]
    R -->|Push / Reply| U
```

---

## 2. Logic ใหม่: Multi-Asset Investment Framework & Risk Sizing

รวมกฎการลงทุนทั้งหมดไว้ในโมดูลเดียวที่ [src/analysis/investment_framework.py](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/src/analysis/investment_framework.py) เพื่อให้ business logic บริสุทธิ์ ทดสอบได้ และไม่กระจาย `if/else` ข้ามไฟล์

### 2.1 การแยกประเภทสินทรัพย์ (`detect_asset_class`) และคำถามหลักที่ระบบต้องตอบ

| ประเภทสินทรัพย์ | ตัวอย่าง Ticker | คำถามหลักที่ AI ต้องตอบ | ปัจจัยหลักที่ส่งให้ AI |
| :--- | :--- | :--- | :--- |
| **หุ้น (ระยะยาว)** | `AAPL`, `GOOG`, `PTT.BK` | ธุรกิจนี้ดีไหม และคุ้มราคาเทียบการเติบโตหรือไม่ | รายได้/กำไร, D/E, ROE, FCF, P/E, P/BV, ปันผล, อุตสาหกรรม, ข่าวเปลี่ยนอนาคต |
| **หุ้น (ระยะสั้น)** | `AAPL`, `NVDA` | ราคาจะไปทางไหนเร็วๆ นี้ เข้า-ออกตรงไหน | แนวโน้ม SMA/EMA, RSI, MACD, แนวรับ-ต้าน, RVOL, OBV, ปฏิทินงบ/XD, จุดตัดขาดทุน |
| **หุ้น (ระยะกลาง)** | ค่าเริ่มต้น (`Medium`) | พื้นฐานยังแข็งแรงไหม และจังหวะราคาได้เปรียบไหม | ผสมพื้นฐาน + เทคนิค + ข่าวรายวัน + แผนความเสี่ยง |
| **ทองคำ** | `GC=F`, `XAUUSD=X`, `GLD` | ดอกเบี้ยจริงสหรัฐ ดอลลาร์ เงินเฟ้อ วิกฤต หนุนหรือกดทองวันนี้ | FRED `DFII10` (Real Yield), `DTWEXBGS` (Broad USD), ข่าวมหภาค 3 วันล่าสุด, USD/THB |
| **Forex** | `USDTHB=X`, `USDJPY` | เศรษฐกิจและดอกเบี้ยของสองสกุลฝั่งไหนได้เปรียบ | ส่วนต่างดอกเบี้ย/ท่าทีธนาคารกลาง, เงินเฟ้อ/การจ้างงาน, ดุลการค้า, คำเตือน Leverage |
| **Bitcoin** | `BTC-USD`, `IBIT` | สภาพคล่องโลก กระแสเงิน ETF และโครงสร้างราคาหนุนหรือเสี่ยง | FRED Macro, CoinGecko MCap/FDV/Supply, DefiLlama TVL, ข่าว ETF/กฎระเบียบ/On-chain |
| **Altcoin** | `ETH-USD`, `SOL-USD` | ทิศทาง BTC หนุนไหม และการใช้งานจริงคุ้มความเสี่ยงหรือไม่ | CoinGecko FDV/MCap ratio & Supply, DefiLlama Chain TVL, คำเตือนสภาพคล่อง/แฮก |

### 2.2 การจับคู่กรอบเวลาจากโปรไฟล์ผู้ใช้ (`resolve_horizon`)
- `investment_goal == 'Long'` หรือ `core_strategy in ('Value', 'Dividend', 'DCA')` -> `long_term`
- `investment_goal == 'Short'` หรือ `core_strategy == 'Technical'` -> `short_term`
- อื่นๆ -> `balanced`

### 2.3 สูตรคำนวณความเสี่ยงแบบ Deterministic (`compute_risk_plan`)
ไม่ปล่อยให้ LLM คิดเลขเอง คำนวณใน Python แล้วส่งให้ AI และแสดงบนการ์ด LINE โดยตรง:
- **Stop-Loss:** ใช้แนวรับ 30 วัน ถ้าห่างจากราคาเข้า `1.5%–15%` มิฉะนั้นใช้ค่าสำรองตามความผันผวน (clamped `3%–8%`)
- **Take-Profit:** ใช้แนวต้าน 30 วัน ถ้าระยะให้ `R:R >= 1.2` มิฉะนั้นตั้งเป้า `R:R 1:2`
- **Position Sizing (กฎเสี่ยง 1–2% ต่อไม้):**
  $$\text{Max Loss} = \text{Portfolio Budget} \times \frac{\text{Risk \%}}{100}$$
  $$\text{Max Units} = \min\left(\frac{\text{Max Loss}}{\text{Entry} - \text{Stop Loss}},\ \frac{\text{Portfolio Budget}}{\text{Entry}}\right)$$
  - หุ้น: ปัดลงเป็นจำนวนเต็ม (`floor`)
  - ทอง/Forex/BTC/Altcoin: รองรับหน่วยทศนิยมสูงสุด 4 ตำแหน่ง (แก้ปัญหา BTC ราคาสูงแล้วปัดเป็น `0 หน่วย`)
  - ราคาต่ำกว่า `2.0` (เช่น Forex): แสดงทศนิยม 4 ตำแหน่งอัตโนมัติ

### 2.4 ข้อมูล Input ใหม่จากผู้ใช้ใน LINE
อัปเดตใน [line_ux/carousel_setting_global.json](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/line_ux/carousel_setting_global.json), [src/store.py](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/src/store.py), [src/api/line_webhook.py](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/src/api/line_webhook.py):
- `investment_goal` (ระยะยาว / กลาง / สั้น)
- `core_strategy` (Value / Growth / Dividend / DCA / Technical / Auto)
- `portfolio_budget` (เช่น `50,000`, `100,000`, `500,000` — validate finite & `>= 0`)
- `risk_per_trade_pct` (`1%`, `1.5%`, `2%` — validate `0 < pct <= 5.0`)
- ค่าทั้ง 4 ถูกส่งต่อเข้าไปในทั้ง **Menu -> Report** (`services.py`) และ **Scheduled Job** (`dispatcher.py`)

### 2.5 ตัวชี้วัดเทคนิคและการจัดอันดับข่าวที่อัปเกรด
- **Technical Indicators** ([src/analysis/indicators.py](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/src/analysis/indicators.py)):
  - **RSI(14):** เปลี่ยนจาก SMA เป็น **Wilder's Smoothing** (`ewm(alpha=1/14)`) ให้ตรงกับ TradingView/Yahoo Finance
  - **Volatility:** เปลี่ยนเป็น annualized log-return std (`sqrt(252)`)
  - **Relative Volume (`volume_ratio`):** `latest_volume / 20d_avg_volume` เช็กแรงยืนยัน breakout และสภาพคล่อง
  - **EMA20/50/200, MACD(12/26/9), Bollinger Bands(20, 2σ), OBV**
- **News Pipeline** ([src/global_stock_helper.py](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/src/global_stock_helper.py), [src/analysis/news_cleaning.py](file:///Users/kwankhaos/Desktop/Personal%20Projects/SM_Stock_AIAgent/src/analysis/news_cleaning.py)):
  - คำค้น Google News RSS แยกตามสินทรัพย์พร้อมตัวกรองความสด (`when:3d` สำหรับทอง/Forex/คริปโต, `when:7d` สำหรับหุ้น และ `when:3d` สำหรับข่าวมหภาค)
  - ตัด URL/ขยะ, Deduplicate ด้วย fingerprint, ให้คะแนนคีย์เวิร์ดด้วย **word boundary** สำหรับคำอังกฤษ
  - ให้โบนัสข่าวมหภาคสำหรับ `gold`/`forex`/`btc` และให้ข่าวบริษัทนำหน้าข่าวมหภาคสำหรับ `stock`
  - Tiebreaker ด้วย `published_at` (รองรับทั้ง RFC-2822 และ ISO-8601 `Z`)

---

## 3. Tech Stack (Zero-Cost / Permanent Free Tier)

| Layer | Technology | หมายเหตุ |
| :--- | :--- | :--- |
| **Runtime & Web** | Python 3.11, Flask, Gunicorn (`gthread`, 1 worker, 8 threads, timeout 240s) | Deploy บน GCP Cloud Run (`512MiB`, `min-instances=0`, `cpu-throttling`) |
| **Scheduler** | Google Cloud Scheduler (`0 * * * *`, `Asia/Bangkok`) | ปลุก `/cron/trigger` แบบ synchronous ทุกต้นชั่วโมง (ฟรี 3 jobs/เดือน) |
| **Database & Cache** | Google Cloud Firestore (Native Mode, db: `agent-stocks`) | ฟรี 50,000 reads/day, 20,000 writes/day; เก็บ user, watchlist, schedule, idempotency, global cache |
| **Market & Fundamentals** | `yfinance` + Settrade Open API + Optional Home Relay + FMP | Anti-block provider fallback chain |
| **Macro Data (New)** | **FRED API** (`DFII10`, `DTWEXBGS`) | ฟรีถาวร 120 req/min (env: `FEDERAL_API`) |
| **Crypto Data (New)** | **CoinGecko Demo API** + **DefiLlama Public API** | CoinGecko ~10,000 calls/เดือน (`COIN_GECKO_API`), DefiLlama ไม่ใช้ Key |
| **News** | Finnhub Company News API (US stocks) + Google News RSS | กรอง + จัดอันดับสูงสุด 8 ข่าวต่อสินทรัพย์ |
| **LLM Router** | Multi-provider free-tier failover (`Groq`, `Cerebras`, `Mistral`, `Cloudflare`, `OpenRouter`, `UnoRouter`, `Ollama`) | JSON contract + deterministic fallback เมื่อทุกเจ้าล่ม |
| **Channels & UI** | LINE Messaging API (Flex Messages + Clipboard Action + Loading Animation), Web Chat, Discord | UI ออกแบบตามแนวทาง `antislop-ui` (ลดอีโมจิตกแต่ง, โทน `#0F172A` / `#F1F5F9`) |
| **Secrets** | Google Secret Manager (`env_stocks`) | Parse เข้า environment variables ตอน startup ใน `config.py` |
| **Testing** | `pytest` / `unittest` (64 tests) | ครอบคลุม framework, risk math, caching, scheduler, idempotency, providers |

---

## 4. ระบบ Global Caching ใหม่ (Shared Across All Users)

ทุก Cache เก็บใน Firestore แบบ **แชร์ข้ามทุก User** เพื่อกันไม่ให้ชน rate limit และรองรับการ scale โดยไม่ต้องจ่ายเงินเพิ่ม:

| แหล่งข้อมูล | Firestore Doc Key (`financial_cache` / `market_snapshots`) | TTL | Config Env | ปริมาณยิง API สูงสุด/วัน |
| :--- | :--- | :--- | :--- | :--- |
| **FRED Macro** (`DFII10`, `DTWEXBGS`) | `macro_fred` | **24 ชม.** | `FRED_CACHE_HOURS` | **2 calls/วัน** ทั้งระบบ |
| **CoinGecko Demo** (MCap, FDV, Supply) | `crypto_<coin_id>` | **6 ชม.** | `CRYPTO_CACHE_HOURS` | 4 calls/เหรียญ/วัน |
| **DefiLlama** (All Chains TVL) | `defillama_chains` | **6 ชม.** | `CRYPTO_CACHE_HOURS` | 4 calls/วัน ทั้งระบบ |
| **Finnhub News** (US equities) | `news_finnhub_<SYMBOL>` | **2 ชม.** | `FINNHUB_NEWS_CACHE_HOURS` | 12 calls/หุ้น/วัน |
| **Financial Statements** (Yahoo / FMP) | `<SYMBOL>` | **24 ชม.** | `FinancialsService.CACHE_HOURS` | 1 call/หุ้น/วัน |
| **Market Snapshot** (ราคา + กราฟ) | `market_snapshots/<SYMBOL>` | **15 นาที** | `MARKET_SNAPSHOT_TTL_MINUTES` | แชร์ข้าม user ที่ดูหุ้นเดียวกัน |

> **หมายเหตุสำคัญด้าน Firestore:** ใช้ key แบบ `macro_fred`, `defillama_chains`, `crypto_<id>`, `news_finnhub_<sym>` และเก็บ payload เป็น `dict` เสมอ (หลีกเลี่ยงรูปแบบ `__...__` ที่ Firestore สงวนไว้)

---

## 5. บั๊กสำคัญที่ตรวจพบและแก้ไขแล้ว (Root-Cause Fixes)

| # | ปัญหาที่พบ | สาเหตุราก (Root Cause) | ไฟล์ที่แก้ | ผลลัพธ์ |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Cloud Run Scheduler ไม่ส่ง LINE** | `/cron/trigger` โยนงานเข้า background thread แล้วตอบ `HTTP 200` ทันที ทำให้ Cloud Run freeze CPU ก่อน `push_message` ทำงาน | `src/tasks/queue.py`, `src/tasks/dispatcher.py`, `src/app.py` | เพิ่มโหมด `sync=True` รอจนส่ง LINE เสร็จก่อนคืน HTTP 200 |
| 2 | **Timezone `last_run` เพี้ยน 7 ชม.** | ตัด `tzinfo` ออกจาก UTC `last_run` แล้วเทียบกับเวลา `Asia/Bangkok` ตรงๆ | `src/tasks/dispatcher.py` | แปลง `.astimezone(tz)` ก่อนเทียบวันที่และชั่วโมง |
| 3 | **Scheduler พังเงียบเมื่อมีหุ้น > 1 ตัว** | `analyze_news()` คืน `advice` เป็น `list` แต่ Daily Digest เรียก `r.get('advice', {}).get('outlook')` -> `AttributeError` | `src/tasks/worker.py`, `src/reporting/line_report_renderer.py` | เพิ่ม `_extract_outlook()` รองรับทั้ง `list` และ `dict` + regression test |
| 4 | **Dividend Yield ผิดเป็น 31.0% แทน 0.31%** | `yfinance` เวอร์ชันใหม่คืน `dividendYield` เป็นเปอร์เซ็นต์อยู่แล้ว แต่โค้ดเดิมคูณ 100 เมื่อ `< 1.0` | `src/data/providers/yahoo_provider.py`, `src/data_relay_agent.py` | คำนวณจาก `dividendRate / price * 100` เป็นหลัก + กัน `float()` error |
| 5 | **Firestore Reject Reserved Doc ID (`400`)** | Cache keys ใช้รูปแบบ `__MACRO_FRED__` / `__CRYPTO_*__` ซึ่งตรงกับ regex ที่ Firestore สงวน (`^__.*__$`) | `fred_macro_provider.py`, `crypto_metrics_provider.py`, `finnhub_news_provider.py` | เปลี่ยนเป็น non-reserved IDs (`macro_fred`, `crypto_*`, `news_finnhub_*`) + assert ใน test |
| 6 | **News Ranking กลับหัว + False Positive** | Sort tuple `0 if company_news else 1` กับ `reverse=True` ทำให้ macro ชนะ company และ substring match `'war'`/`'sec'` ติดคำว่า `forward`/`sector` | `src/analysis/news_cleaning.py` | กลับลำดับ tiebreaker, ใช้ regex word boundary `\b...\b`, แก้ `fromisoformat()` สำหรับ ISO `Z` |
| 7 | **Daily Digest แสดงสี `Negative` เป็นสีเหลือง** | `OUTLOOK_CONFIG` ขาด key `'Negative'` และ `'Mixed'` จึง fallback เป็น `'Neutral'` | `src/reporting/line_report_renderer.py` | เพิ่ม `'Negative'` (`#B42318`) และ `'Mixed'` |
| 8 | **Position Size BTC ปัดเป็น 0 / Forex เหลือ 2 ตำแหน่ง** | ใช้ `floor` เป็นจำนวนเต็มทุกสินทรัพย์และปัดทศนิยม 2 ตำแหน่งตายตัว | `src/analysis/investment_framework.py`, `src/analysis/indicators.py` | รองรับหน่วยทศนิยมสำหรับคริปโต/ทอง/Forex และทศนิยม 4 ตำแหน่งเมื่อราคา `< 2.0` |
| 9 | **`/debug/config` โชว์ LLM keys เป็น EMPTY** | `status('GROQ_API_KEY') or status('GROQ_API')` short-circuit เพราะ `'PLACEHOLDER/EMPTY'` เป็น truthy string | `src/app.py` | เปลี่ยนมาเช็กจาก `Config.*` โดยตรง *(แก้ในเครื่องแล้ว รอ push รอบหน้า)* |

---

## 6. หลักฐานการตรวจสอบ (Measured Verification)

- **Automated Tests:** `/Users/kwankhaos/miniconda3/envs/stock-agent/bin/pytest tests/ -q` -> **64 passed, 0 failed**
- **Live Cloud Run Endpoints (`https://agent-stocks-service-1025686285464.asia-southeast1.run.app`):**
  - `GET /health` -> `HTTP 200` (`{"status":"ok"}`)
  - `GET /debug/config` -> `HTTP 200` (`DATA_BACKEND: "firestore"`, `FEDERAL_API: "SET"`, `COIN_GECKO_API: "SET"`, `FINNHUB_API_KEY: "SET"`)
  - `GET /debug/scheduler?time=18:00` -> `HTTP 200` (`active_schedules_due: 1`, `timezone: "Asia/Bangkok"`, `query_error: null`)
  - `POST /cron/trigger?time=18:00&force=true` -> `HTTP 200` in `24.21s` (`processed: 1`, push เข้า LINE สำเร็จ)
  - `POST /cron/trigger?time=18:00` (ไม่ใส่ `force`) -> `HTTP 200` in `0.13s` (`processed: 0`, กันส่งซ้ำทำงานถูกต้อง)
- **Live Data Smoke Test:** CoinGecko + DefiLlama ดึงข้อมูลสด `BTC-USD` สำเร็จ (`Market Cap $969.59B; FDV $969.59B (FDV/MCap 1.00x); หมุนเวียน 95.8% ของ Max Supply; TVL (Bitcoin) $433.7M`)

---

## 7. ตัวอย่าง Bullet สำหรับ Resume

### ภาษาอังกฤษ (EN)
- **Architected a zero-cost serverless multi-asset AI research bot** (Stocks, Gold, Forex, BTC, Altcoins) on **GCP Cloud Run, Cloud Scheduler, and Firestore**, combining deterministic financial/risk math (Wilder's RSI, log-return volatility, RVOL, 1–2% position sizing) with multi-provider free-tier LLM failover (`Groq`, `Cerebras`, `Mistral`, `OpenRouter`).
- **Designed a multi-tier shared Firestore caching layer** for rate-limited external APIs (**FRED** `DFII10`/`DTWEXBGS` 24h, **CoinGecko** FDV/Supply 6h, **DefiLlama** TVL 6h, **Finnhub** 2h, market snapshots 15m), keeping macro calls to **2 requests/day system-wide** regardless of user count.
- **Diagnosed and resolved production serverless & data bugs** including Cloud Run CPU-freeze dropping async cron jobs, UTC/ICT timezone deduplication drift, Firestore reserved-ID cache failures, `yfinance` 100x dividend yield mis-scaling, and multi-stock digest crashes — verified by **64 automated tests** and live Cloud Run endpoint checks.
- **Improved news signal quality and UX** via asset-specific Google News RSS queries with recency filters (`when:3d`/`when:7d`), word-boundary impact scoring, ISO-8601 timestamp tiebreaking, and restrained anti-slop LINE Flex cards with 1-tap clipboard copy.

### ภาษาไทย (TH)
- **ออกแบบและพัฒนา AI Agent วิเคราะห์การลงทุนหลายสินทรัพย์** (หุ้น, ทองคำ, Forex, BTC, Altcoin) แบบ Serverless งบ **\$0/เดือน** บน GCP Cloud Run + Cloud Scheduler + Firestore ผสานสูตรคำนวณเชิงกำหนด (Wilder's RSI, RVOL, Position Sizing กฎเสี่ยง 1–2%) เข้ากับ Multi-Provider LLM Failover
- **วางระบบ Shared Global Cache บน Firestore** สำหรับ API ที่มี rate limit (FRED 24 ชม., CoinGecko/DefiLlama 6 ชม., Finnhub 2 ชม., Snapshot 15 นาที) ลดการเรียก FRED เหลือเพียง **2 requests/วันทั้งระบบ**
- **ไล่แก้บั๊ก Production จาก Root Cause** เช่น Cloud Run freeze background thread ก่อน push LINE, timezone mismatch UTC/ICT, Firestore reserved document ID, dividend yield คูณ 100 ผิดพลาด และ multi-stock digest crash พร้อมชุดทดสอบ **64/64 tests**

---

## 8. ข้อจำกัดที่ทราบ (Honest Free-Tier Gaps) & Roadmap ต่อไป
- **ข้อมูลที่ยังไม่มี API ฟรีถาวร (อาศัยข่าวรายวันแทน):** ยอดซื้อขายสุทธิต่างชาติ/สถาบันตลาดหุ้นไทย (SET), BTC Spot ETF net flow รายวัน, ตาราง Token Unlocks, On-chain Exchange Inflow/Outflow, ยอดซื้อทองคำของธนาคารกลาง
- **Roadmap ถัดไป:**
  1. เพิ่ม **Jina Reader** (`r.jina.ai/<URL>`) ดึงเนื้อหาข่าวเด่น 2–3 ข่าวแรกเป็น Markdown ให้ AI อ่านลึกขึ้น (ฟรีถาวร ไม่กิน RAM)
  2. เพิ่ม **Langfuse** (Hobby plan ฟรี 50,000 observations/เดือน) สำหรับติดตาม latency, token usage, และ failover rate ของ LLM แต่ละเจ้า
  3. ทำความสะอาดอีโมจิที่เหลือในหน้าจอเก่าบางจุด (`news_detail_renderer.py`, ข้อความตอบกลับใน `line_webhook.py`, `line_ux/analysis.json`)
