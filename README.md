# 🔭 Alpha Lens — Institutional Conviction Monitor

Scans the **Midcap 150 + Smallcap 250** universe and surfaces stocks where institutional money is quietly building positions before the price catches up.

Built with a fund manager's lens — think JioBlackRock, WhiteOak, Navi AMC.

---

## What It Does

Flags stocks where **ALL** of the following align:

| Signal | Threshold |
|--------|-----------|
| FII / Institutional holding shift | ≥ 1.5% QoQ |
| Promoter holding stable or increasing | No reduction > 2% |
| Revenue growth | ≥ 12% YoY |
| ROE | ≥ 10% |
| PE vs sector median | ≤ 85% (undervalued) |
| 30-day price move | ≤ 8% (market hasn't priced it yet) |

**Output:** A self-contained HTML dashboard with verdict for each flagged stock — Strong Buy Signal / Watch Closely / Mild Interest.

---

## Setup

```bash
# 1. Clone the repo
git clone https://github.com/Hemant-Ralhan/Alpha-lens.git
cd Alpha-lens

# 2. Install dependencies
pip install -r requirements.txt

# 3. Add your credentials
cp credentials.env.example credentials.env
# Edit credentials.env and fill in your Groww TOTP_KEY and TOTP_SECRET

# 4. Run
python monitor.py           # full scan (~90 stocks)
python monitor.py --quick   # quick scan (50 stocks)
```

---

## How It Tracks Changes

On every run, `monitor.py` saves a snapshot of holdings data to `holdings_snapshot.json`. The next run compares against this baseline — that's how it detects FII/Promoter shifts over time.

Run it **weekly** (ideally after quarter-end shareholding data updates, ~21 days after Q close) for the most meaningful signals.

---

## Data Sources

- **Groww API** — authentication + your personal portfolio
- **Yahoo Finance** — live prices, fundamentals, institutional holder %

---

## Disclaimer

Not financial advice. For research and educational purposes only. Always do your own due diligence before investing.
