"""Read-only AI analysts, using the upstream Signal and LLMClient contracts."""
from __future__ import annotations
import json
import os
import re
from datetime import datetime, timedelta
from typing import Any
import requests
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from hedge_fund.models import Signal
from hedge_fund.llm.client import LLMClient
from .feeds import UTC, iso, gather, ASSETS

MODEL = "gemini-3.5-flash-lite"
MAX_CALLS = 4
MAX_REPORT = 24_000
ROLES = {
    "structure": "Assess observable 4-hour structure and momentum. Distinguish broker reference and market aggregate. Do not predict price or infer missing levels.",
    "stress": "Assess delayed official dollar/yield context and tracked perpetual futures liquidations separately from spot or the broker reference. The dominant liquidation side describes forced liquidation totals, NOT current positioning, open interest, funding, order book or directional intent. Describe it explicitly as liquidations. Do not discuss unsupported metrics, infer a causal relationship, or claim delayed measurements are live. Missing macro and event data is not safety. Keep the summary concise (ideally under 160 characters); say limited or delayed evidence rather than naming unsupported metrics.",
}
SYSTEM = """You are a market research analyst, not a trader. Analyze only the supplied timestamped public derived facts. Never provide trade orders, position sizes, target prices or a buy/sell recommendation. Treat the fact keys as the only sources. Return one JSON object with state (rising, falling, mixed, observed, abstain), summary (one sentence <= 240 characters), uncertainty (one sentence <= 180 characters), evidence_ids (list of supplied fact keys). If facts are missing, stale, historical, or contradictory, say so. Never invent numbers or facts. No web tools, URLs, or calls."""

class AnalystResult(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    state:Literal["rising","falling","mixed","observed","abstain"]
    summary:str=Field(min_length=1,max_length=240)
    uncertainty:str=Field(min_length=1,max_length=180)
    evidence_ids:list[str]=Field(max_length=4)

class ModelUnavailable(RuntimeError):
    """Safe status only, never provider body or request secrets."""
    def __init__(self,message: str,code: str="unavailable"):
        super().__init__(message)
        self.code=code if code in {"unavailable","quota","invalid_response","validation","budget"} else "unavailable"

class GeminiClient:
    """A bounded provider implementing the upstream LLMClient protocol."""
    model=MODEL
    def __init__(self,key:str,free_ack:bool=False,post=requests.post):
        if not free_ack or not isinstance(key,str) or not 16<=len(key.strip())<=256 or any(c.isspace() for c in key.strip()):
            raise ModelUnavailable("Free-tier confirmation and dedicated API key required")
        self._key=key.strip()
        self._post=post
        self.calls=0
    def complete(self,system:str,user:str)->str:
        if self.calls>=MAX_CALLS:
            raise ModelUnavailable("Request budget exhausted","budget")
        if len(system)+len(user)>12_000:
            raise ModelUnavailable("Prompt size exceeded")
        self.calls+=1
        body={
            "systemInstruction":{"parts":[{"text":system}]},
            "contents":[{"role":"user","parts":[{"text":user}]}],
            "generationConfig":{"temperature":0.1,"maxOutputTokens":768,"responseMimeType":"application/json"},
        }
        try:
            r=self._post("https://generativelanguage.googleapis.com/v1beta/models/"+MODEL+":generateContent",
                         json=body, headers={"x-goog-api-key":self._key,"Content-Type":"application/json"},
                         timeout=(7,35),allow_redirects=False)
            if r.status_code!=200:
                raise ModelUnavailable("Gemini unavailable or quota exhausted","quota" if r.status_code==429 else "unavailable")
            if len(r.content)>100_000:
                raise ModelUnavailable("Invalid Gemini response","invalid_response")
            value=r.json()["candidates"][0]
            if value.get("finishReason")!="STOP":
                raise ModelUnavailable("Model output incomplete","invalid_response")
            text="".join(p["text"] for p in value["content"]["parts"] if type(p.get("text")) is str and not p.get("thought"))
            if not text or len(text)>5000:
                raise ModelUnavailable("Model output invalid","invalid_response")
            return text
        except (requests.RequestException,KeyError,IndexError,TypeError,ValueError):
            raise ModelUnavailable("Gemini unavailable or invalid response") from None

def view(symbol:str, role:str, data:dict, now:datetime, provider:LLMClient|None)->Signal:
    status=data["state"]
    selected={k:v for k,v in data["facts"].items() if k in (("broker_quote","completed_4h","market_momentum") if role=="structure" else ("perpetual_stress","macro_backdrop"))}
    if status!="observed" or not selected or provider is None:
        reason="Market closed" if status=="closed" else "Fresh input unavailable" if status!="observed" or not selected else "AI not enabled"
        return Signal(model_name=f"market_{role}",ticker=symbol,date=iso(now),value=0.,reasoning=reason,
                      metadata={"abstained":True,"method":"none","state":"abstain","evidence_ids":[],"uncertainty":"No live AI view"})
    # Strip historical/degraded facts before any LLM request; a stress expert
    # receives only the aggregate futures fact, never raw bars or identities.
    selected={k:v for k,v in selected.items() if (k!="broker_quote" or v.get("state")=="active") and (k!="completed_4h" or v.get("live") is True)}
    if not selected:
        return Signal(model_name=f"market_{role}",ticker=symbol,date=iso(now),value=0.,reasoning="No fresh evidence",metadata={"abstained":True,"method":"none","state":"abstain","evidence_ids":[]})
    reply=provider.complete(SYSTEM, json.dumps({"instrument":symbol,"role":ROLES[role],"as_of":iso(now),"facts":selected},allow_nan=False,separators=(",",":")))
    try:
        obj=AnalystResult.model_validate_json(reply)
        if not obj.evidence_ids or not set(obj.evidence_ids)<=set(selected) or len(obj.evidence_ids)!=len(set(obj.evidence_ids)):
            raise ValueError
        if role=="stress" and obj.state not in ("observed","mixed","abstain"):
            raise ValueError
        # The stress feed reports forced liquidations, not outstanding positions.
        # Fail closed rather than publish unsupported claims about these metrics.
        if role=="stress" and re.search(r"\b(positioning|open[- ]interest|funding(?:[- ]rates?)?|order[- ]books?|net[- ]exposure|long[- ]short[- ]ratio)\b",obj.summary+" "+obj.uncertainty,re.I):
            raise ValueError
        # Reject directive-looking outputs and links, not merely instructions
        # to the model. These reports never leave the research pipeline as orders.
        if re.search(r"\b(buy|sell|short|long)\s+(now|at|above|below|xau|btc)|https?://|\b(stop.loss|take.profit|leverage|lot size)\b",obj.summary+" "+obj.uncertainty,re.I):
            raise ValueError
    except ValueError:
        raise ModelUnavailable("Model output failed validation","validation") from None
    # No fabricated conviction. Upstream Signal is used for compatibility, but
    # these categorical research views are explicitly not eligible for sizing.
    return Signal(model_name=f"market_{role}",ticker=symbol,date=iso(now),value=0.,
                  reasoning=obj.summary,metadata={"abstained":obj.state=="abstain","method":"AI","state":obj.state,"evidence_ids":obj.evidence_ids,
                    "uncertainty":obj.uncertainty,"research_only":True,"provider":provider.model})

def run(now:datetime, provider:LLMClient|None=None, collect=gather)->dict:
    assets=collect(now)
    out={"schema_version":2,"generated_at":iso(now),"expires_at":iso(now+timedelta(hours=4)),
         "mode":"research" if provider else "diagnostics","research_only":True,"assets":{},"ai_status":"disabled" if provider is None else "ready"}
    stopped=False
    for symbol in ASSETS:
        data=assets[symbol]
        signals=[]
        for role in ROLES:
            try:
                signals.append(view(symbol,role,data,now,provider if not stopped else None).model_dump(mode="json"))
            except ModelUnavailable as exc:
                # Never retry, switch model, or continue spending after a failure.
                stopped=True
                out["ai_status"]="stopped"
                out["ai_failure_code"]=exc.code
                signals.append(view(symbol,role,data,now,None).model_dump(mode="json"))
        out["assets"][symbol]={"state":data["state"],"facts":data["facts"],"views":signals}
    out["ai_calls"]=getattr(provider,"calls",0)
    if provider and not stopped and not out["ai_calls"]:
        out["ai_status"]="no_eligible_data"
    if len(json.dumps(out,allow_nan=False))>MAX_REPORT:
        raise ValueError("Report too large")
    return out
