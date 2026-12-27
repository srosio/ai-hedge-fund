"""Gold/BTC historical architecture pilot. No credentials, live broker, or AI calls.

Uses the upstream Signal, portfolio blender, hard limits, order builder and
SimBroker. Integer broker shares are *simulation micro-lots*, not actual
contract quantities. Historical values are never served as trading guidance.
"""
from __future__ import annotations
from datetime import datetime, timezone
from math import isfinite
from statistics import mean
from typing import Callable
from hedge_fund.models import Signal
from hedge_fund.portfolio.construction import blend_signals
from hedge_fund.risk.limits import RiskLimits, apply_limits
from hedge_fund.brokers.sim import SimBroker
from hedge_fund.brokers.costs import TradingCosts
from hedge_fund.pipeline.execution import build_orders
from .feeds import ASSETS, BASE, H4, Unavailable, candles, get_json, iso

LOT = {"XAUUSD": 0.01, "BTCUSD": 0.0001}
START_CASH = 10_000.0
LOOKBACK = 15
WEIGHTS = {"paper_ma": 1.0, "paper_momentum": 1.0}
APPROACHES = dict.fromkeys(WEIGHTS, "long_only")
LIMITS = RiskLimits(max_position_pct=.25, max_gross_exposure=.5, max_net_exposure=.5,
                    halve_drawdown_pct=.025, max_drawdown_pct=.05)
COSTS = TradingCosts(spread_bps=10, commission_per_share=0., impact_coefficient=0., min_trade_pct=.005)


def build_views(history: dict[str, list[dict]], as_of: datetime) -> list[Signal]:
    """Two fixed illustrative rules, not fit to results or calibrated confidence."""
    signals=[]
    for symbol in ASSETS:
        rows=history.get(symbol, [])
        usable=len(rows)>=LOOKBACK and all(b["at"]-a["at"]==H4 for a,b in zip(rows[-LOOKBACK:], rows[-LOOKBACK+1:]))
        if usable and rows[-1]["at"]+H4>as_of:
            raise ValueError("Future observation in signal input")
        if usable:
            closes=[x["close"] for x in rows[-LOOKBACK:]]
            values={"paper_ma": 1. if mean(closes[-5:])>mean(closes) else 0.,
                    "paper_momentum": 1. if closes[-1]>closes[-6] else 0.}
        else:
            values=dict.fromkeys(WEIGHTS,0.)
        for name,v in values.items():
            signals.append(Signal(model_name=name,ticker=symbol,date=iso(as_of),value=v,
                metadata={"abstained": not usable,"hypothetical_rule":True},reasoning="Illustrative fixed rule" if usable else "Insufficient contiguous completed bars"))
    return signals


def replay(rows: dict[str,list[dict]], *, cash: float=START_CASH) -> dict:
    """Replay shared 4H closes. Decide only after a close, fill only at the next
    contiguous observed close (conservative delay). No fill across missing bars.
    Existing holdings remain unchanged across gaps; NAV is marked on the next
    jointly observed close. Not a model of actual broker market impact or slippage.
    """
    if not isfinite(cash) or cash<=0: raise ValueError("Invalid simulated cash")
    by={}
    for symbol in ASSETS:
        seq=rows.get(symbol,[])
        if any(not isfinite(r["close"]) or r["close"]<=0 for r in seq): raise ValueError("Invalid close")
        if any(b["at"]<=a["at"] for a,b in zip(seq,seq[1:])): raise ValueError("Non-chronological bars")
        by[symbol]={r["at"]:r for r in seq}
    times=sorted(set(by[ASSETS[0]])&set(by[ASSETS[1]]))
    if len(times)<LOOKBACK+2:
        return {"state":"insufficient_history","common_bars":len(times),"minimum_bars":LOOKBACK+2,"paper_only":True}
    broker=SimBroker(cash, COSTS); hist={s:[] for s in ASSETS}
    peak=cash; maxdd=0.; stopped=False; pending=None; previous=None; decisions=0; skipped=0; trades=0; clamp_count=0; costs=0.; curve=[]; audit=[]
    for opened in times:
        as_of=opened+H4
        prices={s:by[s][opened]["close"]*LOT[s] for s in ASSETS}
        nav=lambda: broker.cash()+sum(p.shares*prices[s] for s,p in broker.positions().items())
        equity=nav(); peak=max(peak,equity); dd=max(0.,(peak-equity)/peak);maxdd=max(maxdd,dd)
        if dd>=LIMITS.max_drawdown_pct: stopped=True
        # A gap invalidates pending decision. A stop remains latched, but exit
        # only at a real observed next close; never synthesize holiday fills.
        if previous is not None and opened-previous!=H4:
            pending=None;skipped+=1
            hist={s:[] for s in ASSETS}
        if pending is not None:
            wanted=dict.fromkeys(ASSETS,0.) if stopped else pending["weights"]
            orders=build_orders(wanted,broker.positions(),prices,equity,min_notional=COSTS.min_trade_pct*equity)
            fills=[]
            for order in orders:
                fill=broker.place_order(order);trades+=1
                costs+=abs(fill.price-order.price)*fill.quantity
                fills.append({"symbol":fill.ticker,"side":fill.side,"lots":fill.quantity})
            if broker.cash() < -1e-7: raise ValueError("Simulated cash became negative")
            if fills:audit.append({"decision_at":pending["at"],"fill_at":iso(as_of),"fills":fills})
        equity=nav();peak=max(peak,equity);dd=max(0.,(peak-equity)/peak);maxdd=max(maxdd,dd)
        if dd>=LIMITS.max_drawdown_pct:stopped=True
        for s in ASSETS:hist[s].append(by[s][opened])
        views=build_views(hist,as_of)
        if any(not v.metadata["abstained"] for v in views) or stopped:
            blend=blend_signals(views,WEIGHTS,.5,mode="long_only",investment_approaches=APPROACHES)
            risk=apply_limits(blend.weights,LIMITS,drawdown=dd)
            weights=dict.fromkeys(ASSETS,0.) if stopped else risk.weights
            clamp_count+=len(risk.clamps);decisions+=1
            pending={"at":iso(as_of),"weights":weights}
        else:pending=None
        curve.append({"at":iso(as_of),"nav":round(equity,2)})
        previous=opened
    equity=nav(); marks={s:round(p.shares*LOT[s],8) for s,p in broker.positions().items()}
    return {"state":"replayed" if decisions else "insufficient_contiguous_history","paper_only":True,"historical_only":True,"strategy":"illustrative fixed 5/15-bar moving average + 5-bar momentum; long-only",
            "source":"Biquote broker-reference completed 4H candles; synchronized timestamps only","from":iso(times[0]+H4),"through":iso(times[-1]+H4),"common_bars":len(times),"skipped_gaps":skipped,
            "virtual_initial_usd":cash,"virtual_nav_usd":round(equity,2),"virtual_cash_usd":round(broker.cash(),2),"return_pct":round(100*(equity/cash-1),3),"max_drawdown_pct":round(maxdd*100,3),"cash_benchmark_return_pct":0.,"paper_holdings_asset_units":marks,
            "decisions":decisions,"simulated_fills":trades,"risk_clamps":clamp_count,"stop_latched":stopped,"assumed_cost_usd":round(costs,2),"half_spread_bps_assumed":COSTS.spread_bps,
            "limitations":"Short rolling historical sample; no live execution, calibrated edge, market impact, margin or real fees. Counts and P&L are hypothetical and not evidence of profitability.",
            "nav_curve":curve,"recent_simulated_fills":audit[-8:]}


def fetch_history(now:datetime,fetch:Callable=get_json)->dict:
    return {s:candles(fetch(BASE+"/api/"+s+"/ohlc?interval=4h&limit=80"),s,now) for s in ASSETS}


def run_simulation(now:datetime,fetch:Callable=get_json)->dict:
    try:return replay(fetch_history(now,fetch))
    except Unavailable:return {"state":"history_unavailable","paper_only":True}
