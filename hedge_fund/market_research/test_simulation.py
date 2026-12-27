from datetime import datetime,timedelta,timezone
from copy import deepcopy
from hedge_fund.market_research.feeds import ASSETS,H4
from hedge_fund.market_research.simulation import replay,build_views,LOOKBACK

START=datetime(2026,12,1,tzinfo=timezone.utc)
def rows(n=48):
    return {s:[{"at":START+i*H4,"close":base*(1+i*.002)} for i in range(n)] for s,base in zip(ASSETS,[3600.,49000.])}

def test_full_upstream_architecture_replays_and_has_costs_and_risk_limits():
    out=replay(rows())
    assert out["state"]=="replayed" and out["paper_only"]
    assert out["simulated_fills"]>0 and out["risk_clamps"]==0
    assert out["virtual_cash_usd"]>=0 and out["assumed_cost_usd"]>0
    assert all(e["decision_at"]<e["fill_at"] for e in out["recent_simulated_fills"])
    assert out["common_bars"]==48 and len(out["nav_curve"])==48

def test_no_lookahead_and_no_fill_in_gap():
    a=rows(); b=deepcopy(a)
    for s in ASSETS:
        b[s][-1]["close"]*=2
    assert replay(a)["nav_curve"][:-1]==replay(b)["nav_curve"][:-1]
    a["XAUUSD"].pop(20)
    out=replay(a)
    assert out["skipped_gaps"]==1
    assert out["common_bars"]==47
    assert all(e["decision_at"]<e["fill_at"] for e in out["recent_simulated_fills"])

def test_insufficient_history_and_cash_only_abstention():
    assert replay(rows(LOOKBACK))["state"]=="insufficient_history"
    a=rows()
    for s in ASSETS:
        for i,r in enumerate(a[s]):r["close"]=1000-i
    out=replay(a)
    assert out["simulated_fills"]==0 and out["virtual_nav_usd"]==10000

def test_drawdown_latches_no_reentry():
    a=rows(60)
    for s in ASSETS:
        for i,r in enumerate(a[s]):
            if i>=24:r["close"]*=.5*(1+(i-24)*.03)
    o=replay(a)
    assert o["stop_latched"] is True and o["paper_holdings_asset_units"]=={}

def test_one_asset_target_is_clamped_and_capital_stays_in_cash():
    a=rows()
    for i,r in enumerate(a['BTCUSD']):r['close']=49000-i*50
    out=replay(a)
    assert out['risk_clamps']>0
    assert 'BTCUSD' not in out['paper_holdings_asset_units']
    assert out['virtual_cash_usd']>7000
