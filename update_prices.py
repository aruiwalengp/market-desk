"""
update_prices.py — refreshes markets/prices.json for the India Sector Rotation Wheel.

What it does
  1. Downloads full daily history for every stock below from Yahoo Finance (NSE, ".NS").
  2. For each stock: last close, all-time high (highest daily High), ATH date, % below ATH.
     If the price history has an unadjusted break (demerger / missed split), the ATH is
     measured from after the last break and marked with "from".
  3. Computes 3-month relative strength of each sector vs the Nifty 50 and turns the
     strongest sectors into a suggested needle angle on the wheel.
  4. Writes markets/prices.json. The web page reads this file on every load.

Run:  pip install -r requirements.txt   then   python update_prices.py
"""
import json
import math
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import yfinance as yf

OUT = Path(__file__).parent / "markets" / "prices.json"
IST = timezone(timedelta(hours=5, minutes=30))
NIFTY = "^NSEI"
RS_DAYS = 63          # ~3 months of trading days for relative strength
BREAK_DOWN = 0.40     # one-day close ratio below this = unadjusted break
BREAK_UP = 2.50       # one-day close ratio above this = unadjusted break

# Sector -> NSE symbols. Names must match the sector names on the wheel exactly.
# Wheel angle of each sector's centre is computed the same way the page does it.
ZONES = [("rec", 0, 90), ("exp", 90, 180), ("late", 180, 270), ("slow", 270, 360)]
SECTORS = [
    ("rec", "NBFC & Fin Svcs", ["BAJFINANCE", "SHRIRAMFIN", "CHOLAFIN", "BAJAJFINSV", "MUTHOOTFIN", "SBICARD", "LICHSGFIN", "M&MFIN", "PFC", "RECLTD"]),
    ("rec", "Private Banks", ["HDFCBANK", "ICICIBANK", "KOTAKBANK", "AXISBANK", "INDUSINDBK", "FEDERALBNK", "IDFCFIRSTB", "BANDHANBNK", "RBLBANK"]),
    ("rec", "PSU Banks", ["SBIN", "BANKBARODA", "CANBK", "PNB", "UNIONBANK", "INDIANB", "BANKINDIA", "MAHABANK"]),
    ("rec", "Auto", ["MARUTI", "M&M", "BAJAJ-AUTO", "EICHERMOT", "HEROMOTOCO", "TVSMOTOR", "ASHOKLEY", "TMPV", "BOSCHLTD", "MOTHERSON"]),
    ("rec", "Realty", ["DLF", "GODREJPROP", "LODHA", "OBEROIRLTY", "PRESTIGE", "PHOENIXLTD", "BRIGADE", "SOBHA"]),
    ("rec", "Consumer Durables", ["TITAN", "HAVELLS", "VOLTAS", "DIXON", "BLUESTARCO", "CROMPTON", "WHIRLPOOL", "AMBER"]),
    ("rec", "Capital Markets", ["BSE", "CDSL", "HDFCAMC", "ANGELONE", "MCX", "CAMS", "KFINTECH", "MOTILALOFS"]),
    ("exp", "Capital Goods", ["LT", "SIEMENS", "ABB", "BHEL", "CUMMINSIND", "THERMAX", "CGPOWER", "HAL"]),
    ("exp", "Infrastructure", ["ADANIPORTS", "GMRAIRPORT", "NCC", "KNRCON", "IRB", "PNCINFRA", "RVNL", "NBCC"]),
    ("exp", "Cement", ["ULTRACEMCO", "AMBUJACEM", "SHREECEM", "ACC", "DALBHARAT", "JKCEMENT", "RAMCOCEM"]),
    ("exp", "Building Materials", ["ASTRAL", "SUPREMEIND", "KAJARIACER", "PIDILITIND", "POLYCAB", "APLAPOLLO", "CERA", "ASIANPAINT"]),
    ("exp", "Logistics", ["CONCOR", "DELHIVERY", "BLUEDART", "TCI", "ALLCARGO", "VRLLOG"]),
    ("exp", "Hotels & Travel", ["INDHOTEL", "INDIGO", "EIHOTEL", "CHALET", "LEMONTREE", "IRCTC", "THOMASCOOK"]),
    ("exp", "Media", ["ZEEL", "SUNTV", "PVRINOX", "NETWORK18", "NAZARA", "SAREGAMA", "TIPSMUSIC"]),
    ("late", "Metals", ["TATASTEEL", "JSWSTEEL", "HINDALCO", "VEDL", "SAIL", "JINDALSTEL", "NATIONALUM", "JSL"]),
    ("late", "Oil & Gas", ["RELIANCE", "ONGC", "OIL", "GAIL", "BPCL", "IOC", "HINDPETRO", "PETRONET", "IGL"]),
    ("late", "Coal & Mining", ["COALINDIA", "NMDC", "HINDZINC", "GMDCLTD", "MOIL", "HINDCOPPER"]),
    ("late", "Chemicals", ["SRF", "DEEPAKNTR", "AARTIIND", "PIIND", "NAVINFLUOR", "TATACHEM", "UPL", "ATUL"]),
    ("late", "PSU (CPSE)", ["NTPC", "ONGC", "COALINDIA", "BEL", "POWERGRID", "OIL", "NHPC", "NLCINDIA", "SJVN", "COCHINSHIP"]),
    ("slow", "FMCG", ["HINDUNILVR", "ITC", "NESTLEIND", "BRITANNIA", "DABUR", "MARICO", "GODREJCP", "TATACONSUM", "COLPAL"]),
    ("slow", "Pharma", ["SUNPHARMA", "DRREDDY", "CIPLA", "DIVISLAB", "LUPIN", "AUROPHARMA", "ZYDUSLIFE", "TORNTPHARM", "ALKEM"]),
    ("slow", "Healthcare", ["APOLLOHOSP", "MAXHEALTH", "FORTIS", "NH", "LALPATHLAB", "METROPOLIS", "MEDANTA", "KIMS"]),
    ("slow", "Power & Utilities", ["NTPC", "POWERGRID", "TATAPOWER", "NHPC", "ADANIPOWER", "JSWENERGY", "TORNTPOWER", "ADANIGREEN", "CESC"]),
    ("slow", "IT Services", ["TCS", "INFY", "HCLTECH", "WIPRO", "TECHM", "PERSISTENT", "COFORGE", "MPHASIS", "LTIM"]),
]


def sector_angles():
    """Centre angle of each sector on the wheel (same maths as the page)."""
    out = {}
    for zid, a_from, a_to in ZONES:
        names = [n for z, n, _ in SECTORS if z == zid]
        w = (a_to - a_from) / len(names)
        for i, n in enumerate(names):
            out[n] = a_from + i * w + w / 2
    return out


def clean(df):
    """Remove bad ticks from Yahoo history.
    1. One-day spikes: a close far from the median of the 5 days on each side is a bad print.
    2. Wild highs: NSE moves are capped near 20% a day, so a High more than 30% above
       both that day's close and the previous close is a bad print; use the close instead."""
    df = df.dropna(subset=["Close", "High"])
    df = df[df["Close"] > 0].copy()
    c = df["Close"]
    before = c.shift(1).rolling(5, min_periods=1).median()
    after = c[::-1].shift(1).rolling(5, min_periods=1).median()[::-1]
    spike = ((c / before > 2.5) & (c / after > 2.5)) | ((c / before < 0.4) & (c / after < 0.4))
    df = df[~spike.fillna(False)]
    ref = pd.concat([df["Close"], df["Close"].shift(1)], axis=1).max(axis=1)
    bad_high = df["High"] > ref * 1.30
    df.loc[bad_high, "High"] = df.loc[bad_high, "Close"]
    return df


def find_break(df):
    """A real break (demerger, missed split) is a lasting level change: the median of the
    next 10 closes vs the previous 10 closes moves by more than 2.2x either way.
    Returns the date of the last such break, or None."""
    c = df["Close"]
    ratio = c / c.shift(1)
    cand = df.index[(ratio < BREAK_DOWN) | (ratio > BREAK_UP)]
    last = None
    for d in cand:
        i = df.index.get_loc(d)
        prev, nxt = c.iloc[max(0, i - 10):i], c.iloc[i:i + 10]
        if len(prev) < 3 or len(nxt) < 3:
            continue
        lvl = nxt.median() / prev.median()
        if lvl < 1 / 2.2 or lvl > 2.2:
            last = d
    return last


def stock_stats(sym, df, asof):
    """df: daily OHLC with DatetimeIndex. Returns the dict the page expects, or None."""
    df = clean(df)
    if len(df) < 2:
        return None
    rec = {}
    start = find_break(df)
    if start is not None:
        df = df[df.index >= start]
        rec["from"] = start.strftime("%Y-%m-%d")
    close = float(df["Close"].iloc[-1])
    hi_idx = df["High"].idxmax()
    ath = max(float(df["High"].max()), close)
    dd = max(0.0, (ath - close) / ath * 100)
    rec = {
        "sym": sym,
        "close": round(close, 2),
        "ath": round(ath, 2),
        "athDate": (df.index[-1] if close >= float(df["High"].max()) else hi_idx).strftime("%Y-%m-%d"),
        "dd": round(dd, 2),
        "last": df.index[-1].strftime("%Y-%m-%d"),
        "since": df.index[0].strftime("%Y"),
        **rec,
    }
    # 3-month return, for relative strength
    rec["_ret"] = (close / float(df["Close"].iloc[-RS_DAYS - 1]) - 1) * 100 if len(df) > RS_DAYS else None
    return rec


def suggest_needle(sector_rs):
    """Circular mean of sector angles weighted by positive relative strength."""
    angles = sector_angles()
    pos = {n: rs for n, rs in sector_rs.items() if rs is not None and rs > 0}
    if not pos:
        return None
    x = sum(rs * math.sin(math.radians(angles[n])) for n, rs in pos.items())
    y = sum(rs * math.cos(math.radians(angles[n])) for n, rs in pos.items())
    if abs(x) < 1e-9 and abs(y) < 1e-9:
        return None
    ang = math.degrees(math.atan2(x, y)) % 360
    strength = math.hypot(x, y) / sum(pos.values())  # 1 = all leaders in one spot, 0 = spread out
    top = sorted(pos, key=pos.get, reverse=True)[:5]
    return {"angle": round(ang, 1), "clarity": round(strength, 2), "top": top}


def fetch(symbols):
    """Download full daily history. Returns {symbol: DataFrame}."""
    tickers = [s + ".NS" for s in symbols] + [NIFTY]
    raw = yf.download(tickers, period="max", interval="1d", auto_adjust=False,
                      group_by="ticker", threads=True, progress=False)
    out = {}
    for t in tickers:
        try:
            df = raw[t][["High", "Close"]].dropna()
            if len(df):
                out[t.replace(".NS", "")] = df
        except KeyError:
            pass
    return out


def build(data):
    now = datetime.now(IST)
    uniq = sorted({s for _, _, syms in SECTORS for s in syms})
    asof = max(df.index[-1] for df in data.values()).strftime("%Y-%m-%d")

    stats, failed, stale = {}, [], []
    for s in uniq:
        df = data.get(s)
        st = stock_stats(s, df, asof) if df is not None else None
        if st is None:
            failed.append(s)
            continue
        if st["last"] != asof:
            stale.append(s)
        stats[s] = st

    nifty_ret = None
    if NIFTY in data and len(data[NIFTY]) > RS_DAYS:
        n = data[NIFTY]["Close"]
        nifty_ret = (float(n.iloc[-1]) / float(n.iloc[-RS_DAYS - 1]) - 1) * 100

    sectors, sector_rs = {}, {}
    for _, name, syms in SECTORS:
        rows = [stats[s] for s in syms if s in stats]
        rets = sorted(r["_ret"] for r in rows if r["_ret"] is not None)
        med = rets[len(rets) // 2] if rets else None
        sector_rs[name] = (med - nifty_ret) if (med is not None and nifty_ret is not None) else None
        sectors[name] = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]

    return {
        "asof": asof,
        "built": now.strftime("%Y-%m-%d %H:%M"),
        "sectors": sectors,
        "rs": {k: (round(v, 2) if v is not None else None) for k, v in sector_rs.items()},
        "rsDays": RS_DAYS,
        "suggest": suggest_needle(sector_rs),
        "failed": failed,
        "flagged": [],
        "stale": stale,
        "broken": sorted(s for s, r in stats.items() if "from" in r),
    }


def main():
    uniq = sorted({s for _, _, syms in SECTORS for s in syms})
    data = fetch(uniq)
    if len(data) < len(uniq) * 0.7:
        sys.exit(f"Only {len(data)} of {len(uniq)} symbols downloaded — keeping the old prices.json.")
    out = build(data)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    s = out["suggest"]
    print(f"Wrote {OUT} · as of {out['asof']} · failed: {out['failed'] or 'none'}"
          + (f" · needle {s['angle']}° (leaders: {', '.join(s['top'])})" if s else ""))


if __name__ == "__main__":
    main()
