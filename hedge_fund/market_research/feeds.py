"""Fixed public feeds, derived facts only; stale data is never a live signal."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import math
import json
import re
import html
import xml.etree.ElementTree as ET
from typing import Any

import pandas as pd
import requests
from hedge_fund.signals.base import QuantModel

UTC = timezone.utc
H4 = timedelta(hours=4)
MIN = timedelta(minutes=1)
ASSETS = ("XAUUSD", "BTCUSD")
BASE = "https://biquote.io"
ML = "https://marketlight.ai"
SOURCES = {"XAUUSD": ("ScoreCM.com","OTC","biquote / ScoreCM XAUUSD broker reference"), "BTCUSD": ("Broker 1","CRYPTO","biquote / Broker 1 BTCUSD reference")}
MAX_BODY = 300_000
FED = "https://www.federalreserve.gov/releases/h10/current/"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month="

class Unavailable(ValueError):
    """Do not include response bodies, headers or credentials in exceptions."""

def number(v: Any, low=0., high=1e12) -> bool:
    return type(v) in (float, int) and math.isfinite(v) and low <= v <= high

def ts(value: Any) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise Unavailable("Invalid source time")
    try:
        r = datetime.fromisoformat(value)
        if r.tzinfo != UTC:
            raise ValueError
        return r
    except ValueError:
        raise Unavailable("Invalid source time") from None

def ms(value: Any) -> datetime:
    if type(value) is not int or not 0 < value < 10**13:
        raise Unavailable("Invalid source timestamp")
    return datetime.fromtimestamp(value / 1000, tz=UTC)

def fresh(at: datetime, now: datetime, max_age: timedelta) -> bool:
    return now - max_age <= at <= now + MIN

def iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")

def get_json(url: str) -> Any:
    # URLs are assembled only from the two literal roots and fixed symbols.
    if not (url.startswith(BASE + "/api/") or url.startswith(ML + "/api/public/") or url.startswith(ML + "/bt/api/public/")):
        raise Unavailable("Source not allowlisted")
    try:
        with requests.get(url, headers={"Accept": "application/json", "User-Agent": "AIHF market research"}, timeout=(7, 12), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise Unavailable("Source response unavailable")
            body = bytearray()
            for chunk in response.iter_content(8192):
                body.extend(chunk)
                if len(body) > MAX_BODY:
                    raise Unavailable("Source response too large")
            return json.loads(body)
    except (requests.RequestException, ValueError, TypeError):
        raise Unavailable("Source unavailable") from None

def _text(url: str, accept: str) -> str:
    if url != FED and not re.fullmatch(re.escape(TREASURY) + r"\d{6}", url):
        raise Unavailable("Official source not allowlisted")
    try:
        with requests.get(url, headers={"Accept":accept,"User-Agent":"AIHF market research"}, timeout=(7,12), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise Unavailable("Official source unavailable")
            body=bytearray()
            for chunk in response.iter_content(8192):
                body.extend(chunk)
                if len(body)>MAX_BODY:
                    raise Unavailable("Official source too large")
            return body.decode("utf-8")
    except (requests.RequestException,ValueError,UnicodeDecodeError):
        raise Unavailable("Official source unavailable") from None

def _clean(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", value)).split())

def _latest_pair(rows, now, age, *, dollar):
    valid=sorted({at:val for at,val in rows if at<=now and now-at<=age and number(val,20 if dollar else 0,500 if dollar else 30)}.items(),reverse=True)
    if len(valid)<2:
        raise Unavailable("Insufficient official readings")
    (at,v),(prior,p)=valid[:2]
    return {"at":iso(at),"prior_at":iso(prior),"value":round(v,3),"change_pct" if dollar else "change_bp":round((v/p-1)*100,3) if dollar else round((v-p)*100,1)}

def parse_dollar(text: str, now: datetime) -> dict:
    release=re.search(r"Release Date:\s*([A-Za-z]+\s+\d{1,2},\s+\d{4})",text,re.I)
    table=re.search(r'<table\b[^>]*class="statistics"[^>]*>(.*?)</table>',text,re.I|re.S)
    if not release or not table:
        raise Unavailable("Official dollar release unavailable")
    try:
        asof=datetime.strptime(release[1],"%B %d, %Y").replace(tzinfo=UTC)
    except ValueError:
        raise Unavailable("Invalid official dollar date") from None
    if not fresh(asof,now,timedelta(days=14)):
        raise Unavailable("Official dollar release stale")
    head=re.search(r"<thead>(.*?)</thead>",table[1],re.I|re.S)
    rows=re.findall(r"<tr\b[^>]*>(.*?)</tr>",table[1],re.I|re.S)
    broad=next((row for row in rows if re.search(r"\b1\)\s*BROAD\s*</th>",row,re.I)),None)
    if not head or not broad:
        raise Unavailable("Broad index unavailable")
    dates=[_clean(x) for x in re.findall(r"<th\b[^>]*>(.*?)</th>",head[1],re.I|re.S)][2:]
    values=[_clean(x) for x in re.findall(r"<td\b[^>]*>(.*?)</td>",broad,re.I|re.S)]
    if len(dates)!=5 or len(values)!=6 or values[0]!="JAN06=100":
        raise Unavailable("Broad index table changed")
    obs=[]
    for d,v in zip(dates,values[1:]):
        try:
            parts=d.replace(".","").split()
            stamp=datetime.strptime(parts[0][:3]+" "+parts[1]+" "+str(asof.year),"%b %d %Y").replace(tzinfo=UTC)
            if stamp>asof:
                stamp=stamp.replace(year=asof.year-1)
            if asof-stamp<=timedelta(days=14):
                obs.append((stamp,float(v)))
        except (IndexError,ValueError):
            continue
    r=_latest_pair(obs,now,timedelta(days=14),dollar=True)
    return {"source":"Federal Reserve H.10 broad dollar index (weekly delayed)",**r}

def parse_treasury(text: str, now: datetime) -> list:
    if re.search(r"<!DOCTYPE|<!ENTITY",text,re.I):
        raise Unavailable("Invalid official XML")
    try:
        root=ET.fromstring(text)
    except ET.ParseError:
        raise Unavailable("Invalid official XML") from None
    rows=[]
    for elem in root.iter():
        if elem.tag.rsplit("}",1)[-1]!="properties":
            continue
        d={x.tag.rsplit("}",1)[-1]:x.text for x in elem}
        try:
            at=datetime.strptime(d["NEW_DATE"][:10],"%Y-%m-%d").replace(tzinfo=UTC)
            v=float(d["BC_10YEAR"])
            rows.append((at,v))
        except (ValueError,KeyError,TypeError):
            continue
    return rows

def fetch_macro(now:datetime, read_text=_text)->dict|None:
    # No live causal claims: dates belong to official readings, not fetch time.
    out={}
    try:
        out["dollar"]=parse_dollar(read_text(FED,"text/html"),now)
    except Unavailable:
        pass
    try:
        rows=parse_treasury(read_text(TREASURY+now.strftime("%Y%m"),"application/xml"),now)
        if now.day<=8:
            prior=now.replace(day=1)-timedelta(days=1)
            try:
                rows+=parse_treasury(read_text(TREASURY+prior.strftime("%Y%m"),"application/xml"),now)
            except Unavailable:
                pass
        out["yield10"]={"source":"US Treasury daily nominal 10Y yield (delayed)",**_latest_pair(rows,now,timedelta(days=10),dollar=False)}
    except Unavailable:
        pass
    return {"source":"Official delayed macro context",**out} if out else None

def quote(data: Any, symbol: str, now: datetime) -> dict:
    if symbol not in ASSETS or not isinstance(data, dict):
        raise Unavailable("Invalid quote")
    q = data.get(symbol)
    if not isinstance(q, dict) or q.get("symbol") != symbol or q.get("source") != SOURCES[symbol][0] or q.get("exchange") != SOURCES[symbol][1]:
        raise Unavailable("Unverified broker instrument")
    at = ts(q.get("timestamp"))
    if ts(q.get("lastQuoteAt")) != at or not fresh(at, now, timedelta(days=7)):
        raise Unavailable("Old broker quote")
    bid, ask = q.get("bid"), q.get("ask")
    if not number(bid, 1, 1e7) or not number(ask, bid, bid*1.02) or q.get("marketState") not in ("open", "closed") or type(q.get("stale")) is not bool:
        raise Unavailable("Invalid broker quote")
    active = q["marketState"] == "open" and q["stale"] is False and fresh(at, now, 5*MIN)
    return {"at": iso(at), "mid": round((bid + ask)/2, 4), "spread": round(ask-bid, 4),
            "state": "active" if active else "closed" if q["marketState"] == "closed" else "inactive",
            "source": SOURCES[symbol][2]}

def candles(data: Any, symbol: str, now: datetime) -> list[dict]:
    if not isinstance(data, dict) or data.get("symbol") != symbol or data.get("interval") != "4h":
        raise Unavailable("Invalid candle instrument")
    rows = data.get("bars")
    if not isinstance(rows, list) or not 10 <= len(rows) <= 110:
        raise Unavailable("Invalid candle count")
    result = []
    seen = set()
    for bar in rows:
        if not isinstance(bar, dict):
            raise Unavailable("Invalid bar")
        opened = ts(bar.get("openTime"))
        if opened.timestamp() % H4.total_seconds() or opened in seen or not fresh(opened, now, timedelta(days=32)):
            raise Unavailable("Invalid bar time")
        seen.add(opened)
        if bar.get("isOpen") is True or opened + H4 > now:
            continue
        o,h,l,c = (bar.get(k) for k in ("open","high","low","close"))
        if bar.get("isOpen") is not False or not all(number(v, 1, 1e7) for v in (o,h,l,c)) or not l <= min(o,c) <= max(o,c) <= h or h <= l or type(bar.get("tickVolume")) is not int or bar["tickVolume"] < 1:
            raise Unavailable("Invalid completed bar")
        result.append({"at": opened, "high": h, "low": l, "close": c})
    result.sort(key=lambda v: v["at"])
    if len(result) < 10:
        raise Unavailable("Not enough completed bars")
    return result

def structure(rows: list[dict], q: dict, now: datetime) -> dict:
    if not rows or not isinstance(q, dict):
        raise Unavailable("No structure")
    through = rows[-1]["at"] + H4
    if not fresh(through, now, timedelta(days=7)):
        raise Unavailable("Historical candles too old")
    # Active quotes need recent completed bars, not previous holiday structure.
    live = q["state"] == "active" and fresh(through, now, 2*H4)
    highs, lows = [], []
    for i in range(2, len(rows)-2):
        window = rows[i-2:i+3]
        if any(b["at"]-a["at"] != H4 for a,b in zip(window,window[1:])):
            continue
        r=rows[i]
        if all(j == 2 or r["high"] > x["high"] for j,x in enumerate(window)):
            highs.append(r["high"])
        if all(j == 2 or r["low"] < x["low"] for j,x in enumerate(window)):
            lows.append(r["low"])
    trend="mixed"
    if len(highs)>=2 and len(lows)>=2:
        if highs[-1]>highs[-2] and lows[-1]>lows[-2]:
            trend="rising"
        elif highs[-1]<highs[-2] and lows[-1]<lows[-2]:
            trend="falling"
    tail=rows[-15:]
    rsi=None
    if len(tail)==15 and all(b["at"]-a["at"]==H4 for a,b in zip(tail,tail[1:])):
        rsi=round(QuantModel._compute_rsi(pd.Series([x["close"] for x in tail], dtype=float)),2)
    recent=rows[-6:]
    return {"at":iso(through),"source":q["source"],"live":live,"completed_bars":len(rows),"trend":trend,
            "support":max((v for v in lows if v<q["mid"]), default=None),
            "resistance":min((v for v in highs if v>q["mid"]), default=None),
            "range_low":min(x["low"] for x in recent), "range_high":max(x["high"] for x in recent),
            "rsi14":rsi}

def marketlight_momentum(data: Any, now: datetime) -> dict:
    if not isinstance(data, dict) or data.get("source")!="Marketlight" or data.get("license")!="CC BY 4.0" or data.get("seg")!="crypto":
        raise Unavailable("Marketlight source unverified")
    at=ms(data.get("builtAt"))
    if not fresh(at,now,10*MIN):
        raise Unavailable("Marketlight momentum stale")
    rows=data.get("rows")
    if not isinstance(rows,list):
        raise Unavailable("No BTC data")
    row=next((x for x in rows if isinstance(x,dict) and x.get("s")=="BTC" and x.get("id")=="bitcoin"),None)
    if row is None:
        raise Unavailable("No BTC data")
    fields={"hour_change_pct":row.get("h1"),"day_change_pct":row.get("d1"),"rsi_4h":row.get("r")}
    bounds={"hour_change_pct":(-100,1000),"day_change_pct":(-100,1000),"rsi_4h":(0,100)}
    valid={k:round(v,2) for k,v in fields.items() if number(v,*bounds[k])}
    if not valid:
        raise Unavailable("No valid momentum")
    return {"at":iso(at),"source":"Marketlight (CC BY 4.0), aggregate market momentum",**valid}

def liquidations(data: Any, symbol: str, now: datetime) -> dict:
    if not isinstance(data,dict) or symbol not in ASSETS:
        raise Unavailable("No liquidation data")
    at=ms(data.get("toMs"))
    start=ms(data.get("fromMs"))
    if not fresh(at,now,15*MIN) or abs((at-start)-timedelta(hours=24))>2*MIN:
        raise Unavailable("Liquidation data stale")
    rows=data.get("bySymbol")
    if not isinstance(rows,list):
        raise Unavailable("Invalid liquidation data")
    matches=[x for x in rows if isinstance(x,dict) and x.get("symbol")==("XAUUSDT" if symbol=="XAUUSD" else "BTCUSDT")]
    if len(matches)!=1:
        raise Unavailable("Instrument not reported")
    row=matches[0]
    if not all(number(row.get(k),0,1e15) for k in ("long","short")):
        raise Unavailable("Invalid liquidation totals")
    return {"at":iso(at),"source":"Marketlight (CC BY 4.0), tracked perpetual futures liquidation totals, separate from broker reference",
            "dominant_liquidation_side": "long" if row["long"]>row["short"] else "short" if row["short"]>row["long"] else "balanced",
            "long_liquidations_24h_usd":round(row["long"],2),
            "short_liquidations_24h_usd":round(row["short"],2),
            "total_liquidations_24h_usd":round(row["long"]+row["short"],2)}

def gather(now: datetime, fetch=get_json, macro_fetch=fetch_macro) -> dict:
    """No account data; only the fixed public endpoints. Missing never means zero."""
    result={}
    def attempt(fn):
        try:
            return fn()
        except Unavailable:
            return None
    liq=attempt(lambda:fetch(ML+"/bt/api/public/liquidations/summary?hours=24"))
    momentum=attempt(lambda:marketlight_momentum(fetch(ML+"/api/public/heatmap?segment=crypto&limit=5"),now))
    macro=attempt(lambda:macro_fetch(now))
    for symbol in ASSETS:
        q=attempt(lambda:quote(fetch(BASE+"/api/latest?symbols="+symbol),symbol,now))
        bars=attempt(lambda:candles(fetch(BASE+"/api/"+symbol+"/ohlc?interval=4h&limit=80"),symbol,now))
        swing=attempt(lambda:structure(bars,q,now)) if q and bars else None
        stress=attempt(lambda:liquidations(liq,symbol,now))
        facts={}
        if q:
            facts["broker_quote"]=q
        if swing:
            facts["completed_4h"]=swing
        if stress:
            facts["perpetual_stress"]=stress
        if macro:
            facts["macro_backdrop"]=macro
        if symbol=="BTCUSD" and momentum:
            facts["market_momentum"]=momentum
        # Never generate a live Gold conclusion while closed/inactive. BTC needs
        # a fresh reference plus recent structure or fresh aggregate momentum.
        active=q is not None and q["state"]=="active" and swing is not None and swing["live"]
        if symbol=="BTCUSD" and momentum:
            active=True
        result[symbol]={"state":"closed" if symbol=="XAUUSD" and q and q["state"]=="closed" else "observed" if active else "unavailable","facts":facts}
    return result
