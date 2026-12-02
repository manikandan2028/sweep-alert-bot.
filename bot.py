"""
CRT 4H Sweep Alert Bot - LIVE version (GitHub Actions).
Each job loops ~70 min, checking every minute.

1) "CROSSED": as soon as the forming 4H candle takes out the previous
   4H candle's high/low (alert immediately, no waiting for close).
2) "CONFIRMED": when that 4H candle closes back inside the range.
Both alerts show unmitigated FVG / OB on 4h,1h,30m,15m,5m.
"""
import os
import time
import json
import subprocess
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
RUN_SECONDS = 70 * 60
INTERVAL = 60


def tg(msg):
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": msg}, timeout=20)
        print("telegram:", r.status_code)
    except Exception as e:
        print("telegram error:", e)


def save_state(seen):
    with open(STATE_FILE, "w") as f:
        json.dump(seen, f)
    if os.environ.get("GITHUB_ACTIONS"):
        subprocess.run(
            'git config user.name bot && '
            'git config user.email bot@users.noreply.github.com && '
            'git add seen.json && git commit -qm state && '
            '(git push -q || (git pull --rebase -q && git push -q))',
            shell=True)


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
    h4_live = rs(h1, "4h")                      # includes forming candle
    data = {                                    # closed candles only
        "4h": h4_live.iloc[:-1],
        "1h": h1.iloc[:-1],
        "30min": rs(m5, "30min").iloc[:-1],
        "15min": rs(m5, "15min").iloc[:-1],
        "5min": m5.iloc[:-1],
    }
    return data, h4_live


def detect_live(h4_live):
    """Forming 4H candle already crossed previous high/low."""
    p, c = h4_live.iloc[-2], h4_live.iloc[-1]
    up, dn = c.h > p.h, c.l < p.l
    if up and not dn:
        return "bearish", c.name, p
    if dn and not up:
        return "bullish", c.name, p
    return None


def detect_closed(h4_live):
    """Last completed 4H candle swept and closed back inside."""
    h4 = h4_live.iloc[:-1]
    p, c = h4.iloc[-2], h4.iloc[-1]
    if c.h > p.h and c.c < p.h and not c.l < p.l:
        return "bearish", c.name, p
    if c.l < p.l and c.c > p.l and not c.h > p.h:
        return "bullish", c.name, p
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


def build_alert(name, d, t, p, kind, price, data):
    if d == "bearish":
        head = f"⚡ {name} – CRT 4H BSL (high) sweep"
        bias = "🔴 SELL-side bias"
        level, target = p.h, p.l
    else:
        head = f"⚡ {name} – CRT 4H SSL (low) sweep"
        bias = "🟢 BUY-side bias"
        level, target = p.l, p.h
    status = ("⏳ CROSSED – 4H candle innum close aagala"
              if kind == "live" else
              "✅ CONFIRMED – 4H candle range kulla thirumba close aachu")
    lines = [head, status, f"{bias} | Level swept: {level:.2f}",
             f"Price: {price:.2f}",
             f"CRT range: {p.h:.2f} – {p.l:.2f} | 50%: {(p.h + p.l) / 2:.2f}",
             f"Target: {target:.2f}",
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
    else:
        tg("✅ CRT sweep alert bot started (live mode)")
        save_state(seen)

    end = time.time() + RUN_SECONDS
    while time.time() < end:
        for name, sym in SYMBOLS.items():
            try:
                data, h4_live = load_all(sym)
                price = h4_live.iloc[-1].c
                for kind, fn in (("live", detect_live),):
                    r = fn(h4_live)
                    if not r:
                        continue
                    d, t, p = r
                    key = f"{name}|{t}|{d}|{kind}"
                    if key in seen:
                        continue
                    seen.append(key)
                    seen = seen[-300:]
                    tg(build_alert(name, d, t, p, kind, price, data))
                    save_state(seen)
            except Exception as e:
                print(name, "error:", e)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
