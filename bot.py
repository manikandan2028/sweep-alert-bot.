"""
4H Sweep Alert Bot - one-shot version for GitHub Actions (free).
Each run: check 4 symbols, send Telegram alert for new 4H sweeps
with unmitigated FVG / Order Block on 4h,1h,30m,15m,5m.
"""
import os
import json
import requests
import pandas as pd
import yfinance as yf

TOKEN = os.environ["TG_TOKEN"]
CHAT_ID = os.environ["TG_CHAT_ID"]
STATE_FILE = "seen.json"

SYMBOLS = {
    "US30": "YM=F",
    "NAS100": "NQ=F",
    "GER40": "^GDAXI",
    "XAUUSD": "GC=F",
}
TFS = ["4h", "1h", "30min", "15min", "5min"]
LOOKBACK = 40


def tg(msg):
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": msg}, timeout=20)
    print("telegram:", r.status_code)


def get(sym, interval, period):
    df = yf.download(sym, interval=interval, period=period,
                     progress=False, auto_adjust=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close"]].dropna()
    df.columns = ["o", "h", "l", "c"]
    df.index = (df.index.tz_localize("UTC") if df.index.tz is None
                else df.index.tz_convert("UTC"))
    return df


def rs(df, rule):
    return df.resample(rule).agg(
        {"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()


def load_all(sym):
    h1 = get(sym, "1h", "1mo")
    m5 = get(sym, "5m", "5d")
    data = {"4h": rs(h1, "4h"), "1h": h1, "30min": rs(m5, "30min"),
            "15min": rs(m5, "15min"), "5min": m5}
    return {k: v.iloc[:-1] for k, v in data.items()}   # drop forming candle


def detect_sweep(h4):
    p, c = h4.iloc[-2], h4.iloc[-1]
    if c.h > p.h and c.c < p.h:
        return "bearish", c.name, p.h
    if c.l < p.l and c.c > p.l:
        return "bullish", c.name, p.l
    return None


def find_fvg(df, d):
    x = df.iloc[-LOOKBACK:]
    for i in range(len(x) - 1, 1, -1):
        a, c = x.iloc[i - 2], x.iloc[i]
        if d == "bullish" and c.l > a.h:
            lo, hi = a.h, c.l
        elif d == "bearish" and c.h < a.l:
            lo, hi = c.h, a.l
        else:
            continue
        after = x.iloc[i + 1:]
        filled = (len(after) > 0) and (
            (d == "bullish" and (after.l <= lo).any()) or
            (d == "bearish" and (after.h >= hi).any()))
        if not filled:
            return lo, hi
    return None


def find_ob(df, d):
    x = df.iloc[-LOOKBACK:]
    body = (x.c - x.o).abs()
    avg = body.mean()
    for i in range(len(x) - 1, 0, -1):
        k, p = x.iloc[i], x.iloc[i - 1]
        strong = body.iloc[i] > 1.5 * avg
        if d == "bullish" and p.c < p.o and k.c > k.o and strong and k.c > p.h:
            lo, hi = p.l, p.h
        elif d == "bearish" and p.c > p.o and k.c < k.o and strong and k.c < p.l:
            lo, hi = p.l, p.h
        else:
            continue
        after = x.iloc[i + 1:]
        mitigated = (len(after) > 0) and (
            (d == "bullish" and (after.l < lo).any()) or
            (d == "bearish" and (after.h > hi).any()))
        if not mitigated:
            return lo, hi
    return None


def build_alert(name, d, t, level, data):
    arrow = "🔴 SELL-side bias" if d == "bearish" else "🟢 BUY-side bias"
    side = "BSL (high) sweep" if d == "bearish" else "SSL (low) sweep"
    lines = [f"⚡ {name} – 4H {side}",
             f"{arrow} | Level swept: {level:.2f}",
             f"4H candle: {t:%Y-%m-%d %H:%M} UTC", ""]
    found = False
    for tf in TFS:
        fvg, ob = find_fvg(data[tf], d), find_ob(data[tf], d)
        parts = []
        if fvg:
            parts.append(f"FVG {fvg[0]:.2f} – {fvg[1]:.2f}")
        if ob:
            parts.append(f"OB {ob[0]:.2f} – {ob[1]:.2f}")
        if parts:
            found = True
            lines.append(f"{tf.replace('min', 'm')}: " + " | ".join(parts))
    if not found:
        lines.append("FVG/OB: entha timeframe-layum illa")
    return "\n".join(lines)


def main():
    first_run = not os.path.exists(STATE_FILE)
    seen = []
    if not first_run:
        with open(STATE_FILE) as f:
            seen = json.load(f)
    if first_run:
        tg("✅ Sweep alert bot started (GitHub Actions)")

    for name, sym in SYMBOLS.items():
        try:
            data = load_all(sym)
            sw = detect_sweep(data["4h"])
            if not sw:
                continue
            d, t, level = sw
            key = f"{name}|{t}|{d}"
            if key in seen:
                continue
            seen.append(key)
            tg(build_alert(name, d, t, level, data))
        except Exception as e:
            print(name, "error:", e)

    with open(STATE_FILE, "w") as f:
        json.dump(seen[-200:], f)


if __name__ == "__main__":
    main()
