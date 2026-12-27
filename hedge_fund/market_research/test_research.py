from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest
from hedge_fund.market_research.feeds import (
    ASSETS, H4, Unavailable, candles, quote, structure, marketlight_momentum,
    gather, iso, liquidations,
)
from hedge_fund.market_research.engine import GeminiClient, ModelUnavailable, run
from hedge_fund.market_research.seal import seal, unseal

NOW=datetime(2026,12,28,12,3,tzinfo=timezone.utc)
def q(symbol="XAUUSD",at=NOW,closed=False):
    return {symbol:{"symbol":symbol,"source":"ScoreCM.com" if symbol=="XAUUSD" else "Broker 1",
        "exchange":"OTC" if symbol=="XAUUSD" else "CRYPTO","bid":3636.6 if symbol=="XAUUSD" else 50000,"ask":3636.74 if symbol=="XAUUSD" else 50003,
        "timestamp":iso(at),"lastQuoteAt":iso(at),"marketState":"closed" if closed else "open","stale":closed}}

def bars(symbol="XAUUSD",end=NOW.replace(minute=0)):
    values=[3630,3634,3640,3636,3634,3630,3638,3642,3645,3642,3638,3637,3640,3644,3650,3646,3640,3638,3642,3644]
    if symbol=="BTCUSD": values=[x*14 for x in values]
    rows=[{"openTime":iso(end-H4*(len(values)-i)),"open":v,"close":v,"high":v+3,"low":v-3,"volume":0,"tickVolume":20,"isOpen":False} for i,v in enumerate(values)]
    rows.append({**rows[-1],"openTime":iso(end),"isOpen":True})
    return {"symbol":symbol,"interval":"4h","bars":rows}

def momentum(at=NOW):
    return {"source":"Marketlight","license":"CC BY 4.0","seg":"crypto","builtAt":int(at.timestamp()*1000),"rows":[{"s":"BTC","id":"bitcoin","h1":.5,"d1":1.3,"r":65}]}

def liq(at=NOW):
    return {"toMs":int(at.timestamp()*1000),"fromMs":int((at-timedelta(hours=24)).timestamp()*1000),
        "bySymbol":[{"symbol":"BTCUSDT","long":10000,"short":20000},{"symbol":"XAUUSDT","long":20,"short":10}]}

def test_source_time_and_closed_session():
    assert quote(q(),"XAUUSD",NOW)["state"]=="active"
    assert quote(q(at=NOW-timedelta(hours=1)),"XAUUSD",NOW)["state"]=="inactive"
    assert quote(q(closed=True),"XAUUSD",NOW)["state"]=="closed"
    with pytest.raises(Unavailable): quote(q(at=NOW-timedelta(days=8)),"XAUUSD",NOW)
    assert quote(q("BTCUSD"),"BTCUSD",NOW)["state"]=="active"
    with pytest.raises(Unavailable): quote(q("BTCUSD"),"XAUUSD",NOW)

def test_structure_completed_only_and_stale():
    data=bars()
    rows=candles(data,"XAUUSD",NOW)
    assert len(rows)==20
    result=structure(rows,quote(q(),"XAUUSD",NOW),NOW)
    assert result["live"] and result["rsi14"] is not None and result["range_high"]>result["range_low"]
    assert not structure(rows,quote(q(closed=True),"XAUUSD",NOW),NOW)["live"]
    gap=rows[:10]+rows[11:]
    assert structure(gap,quote(q(),"XAUUSD",NOW),NOW)["rsi14"] is None
    duplicate=bars();duplicate["bars"].append(duplicate["bars"][0])
    with pytest.raises(Unavailable):candles(duplicate,"XAUUSD",NOW)
    bad=bars();bad["bars"][0]["high"]=0
    with pytest.raises(Unavailable):candles(bad,"XAUUSD",NOW)

def test_marketlight_freshness_and_instrument_separation():
    assert marketlight_momentum(momentum(),NOW)["rsi_4h"]==65
    with pytest.raises(Unavailable): marketlight_momentum(momentum(NOW-timedelta(hours=1)),NOW)
    assert liquidations(liq(),"XAUUSD",NOW)["total_liquidations_24h_usd"]==30
    assert liquidations(liq(),"BTCUSD",NOW)["total_liquidations_24h_usd"]==30000
    fact=liquidations(liq(),"BTCUSD",NOW)
    assert fact["dominant_liquidation_side"]=="short"
    assert fact["long_liquidations_24h_usd"]==10000
    assert fact["short_liquidations_24h_usd"]==20000
    assert "long_heavy" not in fact
    with pytest.raises(Unavailable): liquidations(liq(NOW-timedelta(hours=1)),"BTCUSD",NOW)
    def fetch(url):
        if "liquidations" in url:return liq()
        if "heatmap" in url:return momentum()
        if "latest" in url:return q(url.split("=")[1],closed=True)
        return bars("XAUUSD" if "XAUUSD" in url else "BTCUSD")
    data=gather(NOW,fetch,macro_fetch=lambda _:None)
    assert data["XAUUSD"]["state"]=="closed"
    assert data["BTCUSD"]["state"]=="observed" # market aggregate remains available even if broker closed

def observed(now):
    return {"XAUUSD":{"state":"observed","facts":{"completed_4h":{"live":True,"trend":"rising"},"perpetual_stress":{"total_liquidations_24h_usd":100}}},
            "BTCUSD":{"state":"observed","facts":{"market_momentum":{"hour_change_pct":1},"perpetual_stress":{"total_liquidations_24h_usd":200}}}}
class Model:
    model="fake"
    def __init__(self):self.calls=0
    def complete(self,system,user):
        self.calls+=1
        fact=next(iter(json.loads(user)["facts"]))
        return json.dumps({"state":"observed","summary":"Observed evidence.","uncertainty":"No prediction.","evidence_ids":[fact]})

def test_no_ai_in_diagnostic_or_closed():
    report=run(NOW,None,observed)
    assert report["schema_version"]==2 and report["ai_calls"]==0
    assert all(x["metadata"]["abstained"] for a in report["assets"].values() for x in a["views"])
    def closed(now):
        r=observed(now);r["XAUUSD"]["state"]="closed";return r
    fake=Model();report=run(NOW,fake,closed)
    assert fake.calls==2 and report["assets"]["XAUUSD"]["state"]=="closed"
    assert all(x["value"]==0 for a in report["assets"].values() for x in a["views"])

def test_independent_ai_calls_and_validated_evidence():
    model=Model();report=run(NOW,model,observed)
    assert report["ai_calls"]==4
    assert all(x["metadata"]["method"]=="AI" and x["value"]==0 for a in report["assets"].values() for x in a["views"])
    class Bad(Model):
        def complete(self,system,user):
            self.calls+=1
            return '{"state":"observed","summary":"invented","uncertainty":"none","evidence_ids":["invented"]}'
    bad=Bad();report=run(NOW,bad,observed)
    assert bad.calls==1 and report["ai_status"]=="stopped" and report["ai_failure_code"]=="validation"
    assert all(x["metadata"]["method"]!="AI" for a in report["assets"].values() for x in a["views"])

def test_liquidations_not_positioning():
    from hedge_fund.market_research.engine import view
    data={"state":"observed","facts":{"perpetual_stress":liquidations(liq(),"BTCUSD",NOW)}}
    class Stress(Model):
        def __init__(self, summary, uncertainty="Coverage is limited."):
            super().__init__()
            self.summary=summary
            self.uncertainty=uncertainty
        def complete(self, system, user):
            self.calls+=1
            payload=json.loads(user)
            assert "NOT current positioning" in payload["role"]
            assert payload["facts"]["perpetual_stress"]["dominant_liquidation_side"]=="short"
            return json.dumps({"state":"observed","summary":self.summary,"uncertainty":self.uncertainty,"evidence_ids":["perpetual_stress"]})
    good=Stress("Tracked short-side liquidations exceeded long-side liquidations.")
    assert view("BTCUSD","stress",data,NOW,good).metadata["method"]=="AI"
    for summary, uncertainty in [
        ("Tracked perpetual futures show short-heavy positioning.", "Limited evidence."),
        ("Open interest is rising.", "Limited evidence."),
        ("Liquidations were short-heavy.", "Funding rates indicate conviction."),
    ]:
        with pytest.raises(ModelUnavailable):
            view("BTCUSD","stress",data,NOW,Stress(summary,uncertainty))

def test_gemini_hard_cap_no_retry_or_fallback():
    with pytest.raises(ModelUnavailable):GeminiClient("x"*30,False)
    class Resp:
        status_code=429
        content=b"private provider response"
    called=[]
    def post(url,**kwargs):
        called.append((url,kwargs))
        return Resp()
    c=GeminiClient("x"*30,True,post=post)
    report=run(NOW,c,observed)
    assert c.calls==1 and report["ai_status"]=="stopped" and report["ai_failure_code"]=="quota"
    assert called[0][0].startswith("https://generativelanguage.googleapis.com/v1beta/models/")
    assert called[0][1]["allow_redirects"] is False
    assert "x"*30 not in json.dumps(report)
    assert "private provider response" not in json.dumps(report)

def test_encrypt_roundtrip_and_tamper(tmp_path):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    priv=tmp_path/"private.pem";pub=tmp_path/"public.pem"
    priv.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    pub.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    report=run(NOW,Model(),observed)
    envelope=seal(report,pub)
    assert "Observed evidence" not in envelope and unseal(envelope,priv)==report
    c=list(envelope);i=len(c)//2;c[i]="A" if c[i]!="A" else "B"
    with pytest.raises(Exception):unseal("".join(c),priv)

def test_macro_dated_official_readings():
    from hedge_fund.market_research.feeds import parse_dollar, parse_treasury, _latest_pair
    text="""Release Date: December 28, 2026
    <table class="statistics"><thead><tr><th>Index</th><th>Base</th>
    <th>Dec. 21</th><th>Dec. 22</th><th>Dec. 23</th><th>Dec. 24</th><th>Dec. 25</th></tr></thead>
    <tr><th>1) BROAD</th><td>JAN06=100</td><td>120.0</td><td>120.1</td><td>120.2</td><td>120.3</td><td>120.4</td></tr></table>"""
    d=parse_dollar(text,NOW)
    assert d["at"].startswith("2026-12-25") and d["change_pct"]>0
    with pytest.raises(Unavailable):parse_dollar(text, NOW+timedelta(days=20))
    xml="""<feed xmlns:m="m" xmlns:d="d"><entry><m:properties><d:NEW_DATE>2026-12-23T00:00:00</d:NEW_DATE><d:BC_10YEAR>4.1</d:BC_10YEAR></m:properties></entry>
    <entry><m:properties><d:NEW_DATE>2026-12-24T00:00:00</d:NEW_DATE><d:BC_10YEAR>4.2</d:BC_10YEAR></m:properties></entry></feed>"""
    pair=_latest_pair(parse_treasury(xml,NOW),NOW,timedelta(days=10),dollar=False)
    assert pair["change_bp"]==10
    with pytest.raises(Unavailable):parse_treasury("<!DOCTYPE data>"+xml,NOW)
