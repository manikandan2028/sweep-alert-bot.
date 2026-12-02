"""
CRT 4H Sweep Alert Bot (TradingView data, IST time, simple alerts)

Candle 1 = previous 4H candle (CRT range).
Candle 2 (forming) crosses candle 1 low  -> BUY SIDE alert
Candle 2 (forming) crosses candle 1 high -> SELL SIDE alert
Alert comes the moment price crosses (no waiting for the close).
"""
import os
import time
import json
import subprocess
import requests
import pandas as pd

os.environ["TZ"] = "UTC"          # tvdatafeed returns local-time stamps
time.tzset()

try:
    from tvDatafeed import TvDatafeed, Interval
except Exception:                  # TradingView lib missing -> Yahoo fallback
    TvDatafeed = None

import yfinance as yf

TOKEN = os.environ["TG_TOKEN"]
CHAT_ID = os.environ["TG_CHAT_ID"]
STATE_FILE = "seen.json"

# name: (TradingView symbol, TradingView exchange, Yahoo fallback symbol)
# Un chart-la symbol per-a tap panni exchange (OANDA / FXCM / TVC...) paaru,
# vera irundha inga maathu.
SYMBOLS = {
    "US30":   ("US30USD",   "OANDA", "YM=F"),
    "NAS100": ("NAS100USD", "OANDA", "NQ=F"),
    "GER40":  ("DE30EUR",   "OANDA", "^GDAXI"),
    "XAUUSD": ("XAUUSD",    "OANDA", "XAUUSD=X"),
}
# Yahoo fallback mattum: 4H candle start alignment (UTC)
H4_OFFSET = {"YM=F": "0h", "NQ=F": "0h", "^GDAXI": "0h", "XAUUSD=X": "2h"}

TFS = ["4h", "1h", "30min", "15min", "5min"]
LOOKBACK = 40
RUN_SECONDS = 70 * 60
INTERVAL = 60
IST = "Asia/Kolkata"

TV_TF = {}
if TvDatafeed:
    TV_TF = {"4h": Interval.in_4_hour, "1h": Interval.in_1_hour,
             "30min": Interval.in_30_minute, "15min": Interval.in_15_minute,
             "5min": Interval.in_5_minute}
_tv = None


# ---------- helpers ----------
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


# ---------- data: TradingView ----------
def tv_get(sym, exch, tf, n):
    global _tv
    try:
        if _tv is None:
            _tv = TvDatafeed()
        df = _tv.get_hist(symbol=sym, exchange=exch,
                          interval=TV_TF[tf], n_bars=n)
    except Exception:
        _tv = None
        raise
    if df is None or len(df) < 5:
        raise RuntimeError(f"TradingView no data {exch}:{sym} {tf}")
    df = df.rename(columns={"open": "o", "high": "h", "low": "l", "close": "c"})
    df = df[["o", "h", "l", "c"]].astype(float)
    df.index = pd.to_datetime(df.index).tz_localize("UTC")
    return df


# ---------- data: Yahoo fallback ----------
def get_y(sym, interval, period):
    df = yf.download(sym, interval=interval, period=period,
                     progress=False, auto_adjust=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close"]].dropna()
    df.columns = ["o", "h", "l", "c"]
    df.index = (df.index.tz_localize("UTC") if df.index.tz is None
                else df.index.tz_convert("UTC"))
    return df


def rs(df, rule, offset="0h"):
    return df.resample(rule, offset=offset).agg(
        {"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()


# ---------- fetch ----------
def fetch_h4_live(cfg):
    tvsym, exch, ysym = cfg
    if TvDatafeed:
        try:
            return tv_get(tvsym, exch, "4h", 60), "tv"
        except Exception as e:
            print("TV fail:", repr(e)[:150])
    h1 = get_y(ysym, "1h", "1mo")
    return rs(h1, "4h", H4_OFFSET.get(ysym, "0h")), "yahoo"


def fetch_zones(cfg, src, h4_live):
    tvsym, exch, ysym = cfg
    data = {"4h": h4_live.iloc[:-1]}
    if src == "tv":
        for tf in TFS[1:]:
            data[tf] = tv_get(tvsym, exch, tf, 120).iloc[:-1]
    else:
        h1 = get_y(ysym, "1h", "1mo")
        m5 = get_y(ysym, "5m", "5d")
        data["1h"] = h1.iloc[:-1]
        data["30min"] = rs(m5, "30min").iloc[:-1]
        data["15min"] = rs(m5, "15min").iloc[:-1]
        data["5min"] = m5.iloc[:-1]
    return data


# ---------- CRT sweep ----------
def detect_live(h4_live):
    p, c = h4_live.iloc[-2], h4_live.iloc[-1]       # candle 1, candle 2
    up, dn = c.h > p.h, c.l < p.l
    if dn and not up:
        return "buy", c.name, p
    if up and not dn:
        return "sell", c.name, p
    return None


# ---------- FVG / OB (direction aligned) ----------
def find_fvg(df, d):
    x = df.iloc[-LOOKBACK:]
    for i in range(len(x) - 1, 1, -1):
        a, c = x.iloc[i - 2], x.iloc[i]
        if d == "buy" and c.l > a.h:
            lo, hi = a.h, c.l
        elif d == "sell" and c.h < a.l:
            lo, hi = c.h, a.l
        else:
            continue
        after = x.iloc[i + 1:]
        filled = (len(after) > 0) and (
            (d == "buy" and (after.l <= lo).any()) or
            (d == "sell" and (after.h >= hi).any()))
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
        if d == "buy" and p.c < p.o and k.c > k.o and strong and k.c > p.h:
            lo, hi = p.l, p.h
        elif d == "sell" and p.c > p.o and k.c < k.o and strong and k.c < p.l:
            lo, hi = p.l, p.h
        else:
            continue
        after = x.iloc[i + 1:]
        mitigated = (len(after) > 0) and (
            (d == "buy" and (after.l < lo).any()) or
            (d == "sell" and (after.h > hi).any()))
        if not mitigated:
            return lo, hi
    return None


# ---------- alert text (simple) ----------
def build_alert(name, d, p, src, data):
    now = pd.Timestamp.now(tz=IST)
    if d == "buy":
        head = f"🟢 {name} – BUY SIDE"
        what, level = "4H low sweep", p.l
    else:
        head = f"🔴 {name} – SELL SIDE"
        what, level = "4H high sweep", p.h
    lines = [head,
             f"{what} | {now:%d %b %H:%M} IST",
             f"Swept: {level:.2f}"]
    if data:
        zl = []
        for tf in TFS:
            fvg, ob = find_fvg(data[tf], d), find_ob(data[tf], d)
            parts = []
            if fvg:
                parts.append(f"FVG {fvg[0]:.1f}–{fvg[1]:.1f}")
            if ob:
                parts.append(f"OB {ob[0]:.1f}–{ob[1]:.1f}")
            if parts:
                zl.append(f"{tf.replace('min', 'm')}: " + " | ".join(parts))
        if zl:
            lines += [""] + zl
    if src != "tv":
        lines += ["", "⚠️ Yahoo data (TradingView kidaikala)"]
    return "\n".join(lines)


# ---------- main ----------
def main():
    seen = []
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            seen = json.load(f)
    else:
        tg("✅ CRT sweep bot started")
        save_state(seen)

    end = time.time() + RUN_SECONDS
    while time.time() < end:
        for name, cfg in SYMBOLS.items():
            try:
                h4_live, src = fetch_h4_live(cfg)
                r = detect_live(h4_live)
                if not r:
                    continue
                d, t, p = r
                key = f"{name}|{t}|{d}"
                if key in seen:
                    continue
                seen = (seen + [key])[-300:]
                try:
                    data = fetch_zones(cfg, src, h4_live)
                except Exception as e:
                    print("zones fail:", repr(e)[:150])
                    data = None
                tg(build_alert(name, d, p, src, data))
                save_state(seen)
            except Exception as e:
                print(name, "error:", repr(e)[:200])
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
