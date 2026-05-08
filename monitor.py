"""
Institutional Conviction Monitor — Alpha Lens
==============================================
Scans Midcap 150 + Smallcap 250 universe for stocks where:
- FII / Promoter / Institutional holding is shifting significantly
- Fundamentals are strong (growth, ROE, low debt)
- Price hasn't caught up yet (undervalued vs peers)

Like a fund manager at JioBlackRock or WhiteOak would screen.

Usage:
    python monitor.py
    python monitor.py --quick   # runs top 50 stocks only (faster)

Setup:
    1. Copy credentials.env.example → credentials.env
    2. Fill in your Groww TOTP_KEY and TOTP_SECRET
    3. pip install -r requirements.txt
    4. python monitor.py
"""

import pyotp
import yfinance as yf
import pandas as pd
import json
import os
import math
import time
import argparse
from datetime import datetime, date
from growwapi import GrowwAPI
from dotenv import load_dotenv

# ─────────────────────────────────────────────
# CREDENTIALS — loaded from credentials.env
# Never hardcode these. Never commit credentials.env to git.
# ─────────────────────────────────────────────
load_dotenv("credentials.env")
TOTP_KEY    = os.getenv("GROWW_TOTP_KEY", "")
TOTP_SECRET = os.getenv("GROWW_TOTP_SECRET", "")

if not TOTP_KEY or not TOTP_SECRET:
    raise ValueError(
        "Missing credentials. Copy credentials.env.example → credentials.env "
        "and fill in your Groww TOTP_KEY and TOTP_SECRET."
    )

# ─────────────────────────────────────────────
# SIGNAL THRESHOLDS (fund manager calibrated)
# ─────────────────────────────────────────────
FII_CHANGE_THRESHOLD        = 1.5   # % point shift in institutional holding
PROMOTER_CHANGE_THRESHOLD   = 2.0   # % point shift in insider/promoter holding
REVENUE_GROWTH_MIN          = 0.12  # 12% minimum revenue growth
ROE_MIN                     = 0.10  # 10% minimum ROE
DEBT_EQUITY_MAX             = 3.0   # max D/E (higher allowed for financials)
PE_DISCOUNT_TO_SECTOR       = 0.85  # stock PE must be ≤85% of sector median
PRICE_MOVE_30D_MAX          = 0.08  # price shouldn't have moved >8% in 30 days

# ─────────────────────────────────────────────
# MIDCAP 150 + SMALLCAP 250 UNIVERSE
# Key names across sectors — financials, pharma, infra, consumer, tech
# ─────────────────────────────────────────────
STOCK_UNIVERSE = [
    # Financials / HFC / NBFC
    "AAVAS.NS", "HOMEFIRST.NS", "APTUS.NS", "CANFINHOME.NS",
    "REPCO.NS", "AADHARHFC.NS", "CREDITACC.NS", "UJJIVANSFB.NS",
    "EQUITASBNK.NS", "SURYODAY.NS", "ESAFSFB.NS", "UTKARSHBNK.NS",
    "SPANDANA.NS", "ARMANFIN.NS", "MANAPPURAM.NS", "MUTHOOTMF.NS",
    # Industrials / Infra / Capital Goods
    "KALPATPOWR.NS", "GPPL.NS", "WELSPUNLIV.NS", "HGINFRA.NS",
    "KNRCON.NS", "PNCINFRA.NS", "SARDAEN.NS", "KIRLOSENG.NS",
    "GRINDWELL.NS", "JYOTISTRUC.NS", "SUZLON.NS", "INOXWIND.NS",
    "VIKRAMSOLR.NS", "WAAREEENER.NS", "PREMIERENE.NS",
    # Pharma / Healthcare
    "GLENMARK.NS", "JUBLPHARMA.NS", "ALKEM.NS", "AJANTPHARM.NS",
    "GRANULES.NS", "NATCOPHARM.NS", "MARKSANS.NS", "SOLARA.NS",
    "SHILPAMED.NS", "MEDPLUS.NS", "KRSNAA.NS", "VIJAYA.NS",
    # Consumer / Retail / FMCG
    "VSTIND.NS", "RADICO.NS", "GLOBUSSPR.NS", "SAPPHIRE.NS",
    "TIPSINDLTD.NS", "CAMPUS.NS", "METRO.NS", "BATAIND.NS",
    "HONASA.NS", "JYOTHYLAB.NS", "BAJAJCON.NS",
    # IT / Tech
    "MPHASIS.NS", "LTTS.NS", "KPITTECH.NS", "PERSISTENT.NS",
    "MASTEK.NS", "SONATSOFTW.NS", "RATEGAIN.NS", "INTELLECT.NS",
    "NEWGEN.NS", "ZENSAR.NS", "TATAELXSI.NS", "BIRLASOFT.NS",
    # Auto / Auto Ancillary
    "ENDURANCE.NS", "MOTHERSON.NS", "SUPRAJIT.NS", "CRAFTSMAN.NS",
    "GABRIEL.NS", "JTEKTINDIA.NS", "SHRIRAMFIN.NS", "SUNDRMFAST.NS",
    # Chemicals / Specialty
    "DEEPAKNITR.NS", "BALRAMCHIN.NS", "JUBLINGREA.NS", "TATACHEM.NS",
    "ATUL.NS", "FLUOROCHEM.NS", "ALKYLAMINE.NS", "VINDHYATEL.NS",
    # Real Estate
    "OBEROIRLTY.NS", "PHOENIXLTD.NS", "SOBHA.NS", "MAHLIFE.NS",
    "KOLTEPATIL.NS", "SUNTECK.NS", "GODREJPROP.NS",
    # Metals / Mining
    "WELCORP.NS", "RATNAMANI.NS", "MAHINDCIE.NS", "JINDALSAW.NS",
    # Media / Telecom
    "NAZARA.NS", "NETWORK18.NS",
]

# Remove duplicates
STOCK_UNIVERSE = list(dict.fromkeys(STOCK_UNIVERSE))

SNAPSHOT_FILE = os.path.join(os.path.dirname(__file__), "holdings_snapshot.json")


# ─────────────────────────────────────────────
# AUTHENTICATION
# ─────────────────────────────────────────────
def get_groww_client():
    totp = pyotp.TOTP(TOTP_SECRET).now()
    access_token = GrowwAPI.get_access_token(api_key=TOTP_KEY, totp=totp)
    return GrowwAPI(access_token)


# ─────────────────────────────────────────────
# FETCH STOCK DATA
# ─────────────────────────────────────────────
def fetch_stock_data(symbol: str) -> dict | None:
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info

        price = info.get('currentPrice') or info.get('regularMarketPrice')
        if not price:
            return None

        # 30-day price change (NaN-safe)
        hist = ticker.history(period="1mo")
        price_30d_change = 0.0
        try:
            if len(hist) >= 5:
                start_price = hist['Close'].iloc[0]
                end_price   = hist['Close'].iloc[-1]
                if start_price and start_price > 0:
                    price_30d_change = (end_price - start_price) / start_price
        except Exception:
            price_30d_change = 0.0

        # Holding data
        major = ticker.major_holders
        insider_pct = 0.0
        inst_pct    = 0.0
        if major is not None and not major.empty:
            try:
                insider_pct = float(major.iloc[0, 0])
                inst_pct    = float(major.iloc[1, 0])
            except Exception:
                pass

        return {
            "symbol":           symbol,
            "name":             info.get('longName') or info.get('shortName', symbol),
            "sector":           info.get('sector', 'Unknown'),
            "industry":         info.get('industry', 'Unknown'),
            "price":            price,
            "market_cap":       info.get('marketCap'),
            "pe":               info.get('trailingPE'),
            "pb":               info.get('priceToBook'),
            "roe":              info.get('returnOnEquity'),
            "debt_equity":      info.get('debtToEquity'),
            "revenue_growth":   info.get('revenueGrowth'),
            "earnings_growth":  info.get('earningsGrowth'),
            "insider_pct":      insider_pct,
            "inst_pct":         inst_pct,
            "price_30d_chg":    price_30d_change,
            "fetched_at":       datetime.now().isoformat(),
        }
    except Exception:
        return None


# ─────────────────────────────────────────────
# SNAPSHOT MANAGEMENT (track changes over time)
# ─────────────────────────────────────────────
def load_snapshot() -> dict:
    if os.path.exists(SNAPSHOT_FILE):
        with open(SNAPSHOT_FILE) as f:
            return json.load(f)
    return {}


def save_snapshot(data: dict):
    with open(SNAPSHOT_FILE, 'w') as f:
        json.dump(data, f, indent=2)


# ─────────────────────────────────────────────
# SIGNAL ENGINE
# ─────────────────────────────────────────────
def compute_signal(current: dict, previous: dict | None, sector_pe_map: dict) -> dict:
    signals = []
    score   = 0

    # --- Institutional holding shift ---
    inst_chg = 0.0
    if previous and previous.get('inst_pct') is not None:
        inst_chg = (current['inst_pct'] - previous['inst_pct']) * 100
        if inst_chg >= FII_CHANGE_THRESHOLD:
            signals.append(f"Institutions added +{inst_chg:.1f}%")
            score += 3
        elif inst_chg <= -FII_CHANGE_THRESHOLD:
            signals.append(f"Institutions reduced {inst_chg:.1f}%")
            score -= 2

    # --- Promoter/insider holding shift ---
    ins_chg = 0.0
    if previous and previous.get('insider_pct') is not None:
        ins_chg = (current['insider_pct'] - previous['insider_pct']) * 100
        if ins_chg >= PROMOTER_CHANGE_THRESHOLD:
            signals.append(f"Promoter increased +{ins_chg:.1f}%")
            score += 2
        elif ins_chg <= -PROMOTER_CHANGE_THRESHOLD:
            signals.append(f"⚠️ Promoter reduced {ins_chg:.1f}%")
            score -= 3

    # --- Fundamentals ---
    roe = current.get('roe') or 0
    if roe >= ROE_MIN:
        signals.append(f"ROE strong at {roe*100:.1f}%")
        score += 1

    rev_growth = current.get('revenue_growth') or 0
    if rev_growth >= REVENUE_GROWTH_MIN:
        signals.append(f"Revenue growing {rev_growth*100:.1f}% YoY")
        score += 2
    elif rev_growth < 0:
        signals.append(f"Revenue declining {rev_growth*100:.1f}%")
        score -= 2

    de = current.get('debt_equity')
    if de is not None and de > DEBT_EQUITY_MAX:
        signals.append(f"High D/E: {de:.1f}x")
        score -= 1

    # --- Valuation vs sector ---
    pe = current.get('pe')
    sector = current.get('sector', 'Unknown')
    sector_pe = sector_pe_map.get(sector)
    if pe and sector_pe and pe <= sector_pe * PE_DISCOUNT_TO_SECTOR:
        signals.append(f"PE {pe:.1f}x vs sector {sector_pe:.1f}x — undervalued")
        score += 2

    # --- Price hasn't moved yet ---
    p30 = current.get('price_30d_chg') or 0
    if abs(p30) <= PRICE_MOVE_30D_MAX and score >= 3:
        signals.append(f"Price flat ({p30*100:+.1f}% in 30d) — market hasn't priced it in")
        score += 1

    # --- Verdict ---
    if score >= 6:
        verdict = "🟢 STRONG BUY SIGNAL"
    elif score >= 4:
        verdict = "🟡 WATCH CLOSELY"
    elif score >= 2:
        verdict = "⚪ MILD INTEREST"
    else:
        verdict = "🔴 AVOID / WEAK"

    return {
        "score":    score,
        "verdict":  verdict,
        "signals":  signals,
        "inst_chg": inst_chg,
        "ins_chg":  ins_chg,
    }


def build_sector_pe_map(all_data: list[dict]) -> dict:
    sector_pes = {}
    for d in all_data:
        if d and d.get('pe') and d.get('sector'):
            sector_pes.setdefault(d['sector'], []).append(d['pe'])
    return {s: sorted(pes)[len(pes)//2] for s, pes in sector_pes.items() if pes}


# ─────────────────────────────────────────────
# DASHBOARD HTML GENERATOR
# ─────────────────────────────────────────────
def generate_dashboard(flagged: list[dict], all_results: list[dict], run_date: str) -> str:
    rows = ""
    for r in flagged:
        c = r['current']
        s = r['signal']
        verdict_color = {
            "🟢 STRONG BUY SIGNAL": "#00c853",
            "🟡 WATCH CLOSELY":     "#ffd600",
            "⚪ MILD INTEREST":     "#90a4ae",
            "🔴 AVOID / WEAK":      "#d32f2f",
        }.get(s['verdict'], "#90a4ae")

        signals_html = "".join(f"<li>{sig}</li>" for sig in s['signals'])
        inst_arrow   = "▲" if s['inst_chg'] > 0 else ("▼" if s['inst_chg'] < 0 else "—")
        ins_arrow    = "▲" if s['ins_chg'] > 0 else ("▼" if s['ins_chg'] < 0 else "—")

        p30 = c.get('price_30d_chg')
        p30_str = f"{p30*100:+.1f}%" if (p30 is not None and p30 == p30) else "N/A"

        rows += f"""
        <tr>
            <td><strong>{c['symbol'].replace('.NS','')}</strong><br><small>{c['name']}</small></td>
            <td>{c['sector']}</td>
            <td>₹{c['price']:,.1f}</td>
            <td>{f"{c['pe']:.1f}x" if c.get('pe') else 'N/A'}</td>
            <td>{f"{c['pb']:.2f}x" if c.get('pb') else 'N/A'}</td>
            <td>{f"{c['roe']*100:.1f}%" if c.get('roe') else 'N/A'}</td>
            <td>{f"{c['revenue_growth']*100:.1f}%" if c.get('revenue_growth') else 'N/A'}</td>
            <td>{f"{c['inst_pct']*100:.1f}% {inst_arrow}{s['inst_chg']:+.1f}%" if s['inst_chg'] != 0 else f"{c['inst_pct']*100:.1f}%"}</td>
            <td>{f"{c['insider_pct']*100:.1f}% {ins_arrow}{s['ins_chg']:+.1f}%" if s['ins_chg'] != 0 else f"{c['insider_pct']*100:.1f}%"}</td>
            <td>{p30_str}</td>
            <td style="color:{verdict_color};font-weight:bold">{s['verdict']}</td>
            <td><ul style="margin:0;padding-left:16px">{signals_html}</ul></td>
        </tr>"""

    total_scanned = len(all_results)
    flagged_count = len(flagged)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Alpha Lens — Institutional Conviction Monitor — {run_date}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: 'Segoe UI', Arial, sans-serif; background: #0d1117; color: #e6edf3; }}
  header {{ background: linear-gradient(135deg, #161b22, #21262d); padding: 28px 32px; border-bottom: 1px solid #30363d; }}
  header h1 {{ font-size: 22px; font-weight: 700; color: #58a6ff; }}
  header p {{ font-size: 13px; color: #8b949e; margin-top: 6px; }}
  .stats {{ display: flex; gap: 20px; padding: 20px 32px; background: #161b22; border-bottom: 1px solid #30363d; flex-wrap: wrap; }}
  .stat {{ background: #21262d; border-radius: 8px; padding: 14px 20px; min-width: 140px; }}
  .stat .num {{ font-size: 28px; font-weight: 700; color: #58a6ff; }}
  .stat .label {{ font-size: 11px; color: #8b949e; margin-top: 3px; text-transform: uppercase; letter-spacing: 0.5px; }}
  .legend {{ display: flex; gap: 16px; padding: 12px 32px; background: #0d1117; font-size: 12px; flex-wrap: wrap; }}
  .legend span {{ display: flex; align-items: center; gap: 6px; }}
  .table-wrap {{ overflow-x: auto; padding: 20px 32px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ background: #161b22; color: #8b949e; padding: 10px 12px; text-align: left;
        font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px;
        border-bottom: 2px solid #30363d; position: sticky; top: 0; }}
  td {{ padding: 10px 12px; border-bottom: 1px solid #21262d; vertical-align: top; }}
  tr:hover td {{ background: #161b22; }}
  tr:nth-child(even) td {{ background: #0d1117; }}
  ul {{ font-size: 12px; color: #8b949e; line-height: 1.7; }}
  footer {{ padding: 20px 32px; color: #484f58; font-size: 12px; border-top: 1px solid #21262d; }}
</style>
</head>
<body>
<header>
  <h1>🔭 Alpha Lens — Institutional Conviction Monitor</h1>
  <p>Midcap 150 + Smallcap 250 universe &nbsp;|&nbsp; Fund Manager lens: JioBlackRock · WhiteOak · Navi &nbsp;|&nbsp; Run: {run_date}</p>
</header>
<div class="stats">
  <div class="stat"><div class="num">{total_scanned}</div><div class="label">Stocks Scanned</div></div>
  <div class="stat"><div class="num">{flagged_count}</div><div class="label">Flags Raised</div></div>
  <div class="stat"><div class="num">{sum(1 for r in flagged if '🟢' in r['signal']['verdict'])}</div><div class="label">Strong Signals</div></div>
  <div class="stat"><div class="num">{sum(1 for r in flagged if '🟡' in r['signal']['verdict'])}</div><div class="label">Watch List</div></div>
</div>
<div class="legend">
  <span>🟢 Strong Buy Signal (Score ≥6)</span>
  <span>🟡 Watch Closely (Score ≥4)</span>
  <span>⚪ Mild Interest (Score ≥2)</span>
  <span>🔴 Avoid</span>
</div>
<div class="table-wrap">
<table>
  <thead>
    <tr>
      <th>Stock</th><th>Sector</th><th>Price</th><th>P/E</th><th>P/B</th>
      <th>ROE</th><th>Rev Growth</th><th>Inst Holding</th><th>Promoter</th>
      <th>30d Move</th><th>Verdict</th><th>Why</th>
    </tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
</div>
<footer>
  Signals: Inst shift ≥{FII_CHANGE_THRESHOLD}% | Promoter shift ≥{PROMOTER_CHANGE_THRESHOLD}% | Rev growth ≥{REVENUE_GROWTH_MIN*100:.0f}% |
  ROE ≥{ROE_MIN*100:.0f}% | PE ≤{PE_DISCOUNT_TO_SECTOR*100:.0f}% of sector median | 30d price move ≤{PRICE_MOVE_30D_MAX*100:.0f}%<br>
  Data: Groww API + Yahoo Finance &nbsp;|&nbsp; Not financial advice. For research purposes only.
</footer>
</body>
</html>"""


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main(quick=False):
    run_date = datetime.now().strftime("%d %b %Y %H:%M")
    print(f"\n{'='*60}")
    print(f"  ALPHA LENS — INSTITUTIONAL CONVICTION MONITOR")
    print(f"  {run_date}")
    print(f"{'='*60}")

    # Auth
    print("\n[1/4] Authenticating with Groww...")
    groww = None
    your_stocks = []
    try:
        groww = get_groww_client()
        profile = groww.get_user_profile()
        print(f"  ✅ Logged in | UCC: {profile.get('ucc')}")
        holdings = groww.get_holdings_for_user().get('holdings', [])
        your_stocks = [h['trading_symbol'] + '.NS' for h in holdings]
        print(f"  Your holdings: {[h['trading_symbol'] for h in holdings]}")
    except Exception as e:
        print(f"  ⚠️  Groww auth failed: {e} — continuing with Yahoo Finance only")

    # Fetch market data
    universe = STOCK_UNIVERSE[:50] if quick else STOCK_UNIVERSE
    print(f"\n[2/4] Scanning {len(universe)} stocks...")
    snapshot = load_snapshot()
    all_data = []

    for i, sym in enumerate(universe, 1):
        print(f"  [{i:>3}/{len(universe)}] {sym:<25}", end=" ", flush=True)
        data = fetch_stock_data(sym)
        if data:
            all_data.append(data)
            print(f"₹{data['price']:>8,.1f}  |  Inst: {data['inst_pct']*100:.1f}%  |  ROE: {(data['roe'] or 0)*100:.1f}%")
        else:
            print("— no data")
        time.sleep(0.3)

    # Build sector PE map
    sector_pe_map = build_sector_pe_map(all_data)

    # Run signal engine
    print(f"\n[3/4] Running signal engine...")
    flagged = []
    new_snapshot = {}

    for d in all_data:
        sym = d['symbol']
        prev = snapshot.get(sym)
        signal = compute_signal(d, prev, sector_pe_map)

        # Sanitise NaN before saving
        for k, v in d.items():
            if isinstance(v, float) and math.isnan(v):
                d[k] = None

        new_snapshot[sym] = {
            'inst_pct':    d['inst_pct'],
            'insider_pct': d['insider_pct'],
            'pe':          d['pe'],
            'price':       d['price'],
            'date':        date.today().isoformat(),
        }
        if signal['score'] >= 2:
            flagged.append({
                'current':       d,
                'signal':        signal,
                'in_portfolio':  sym in your_stocks,
            })

    flagged.sort(key=lambda x: x['signal']['score'], reverse=True)
    save_snapshot(new_snapshot)

    # Print summary
    print(f"\n[4/4] Results")
    print(f"{'─'*60}")
    print(f"  {len(all_data)} stocks scanned | {len(flagged)} flags raised")
    print(f"{'─'*60}")
    for r in flagged:
        c, s = r['current'], r['signal']
        tag = " ← YOUR HOLDING" if r['in_portfolio'] else ""
        print(f"  {s['verdict']}  {c['symbol'].replace('.NS','')} (Score: {s['score']}){tag}")
        for sig in s['signals']:
            print(f"      · {sig}")

    # Generate dashboard
    out_dir  = os.path.dirname(os.path.abspath(__file__))
    out_path = os.path.join(out_dir, f"dashboard_{date.today().isoformat()}.html")
    with open(out_path, 'w') as f:
        f.write(generate_dashboard(flagged, all_data, run_date))
    print(f"\n  ✅ Dashboard → {out_path}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Alpha Lens — Institutional Conviction Monitor")
    parser.add_argument("--quick", action="store_true", help="Scan top 50 stocks only (faster)")
    args = parser.parse_args()
    main(quick=args.quick)
