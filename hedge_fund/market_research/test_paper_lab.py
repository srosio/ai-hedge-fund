from datetime import datetime,timedelta,timezone
from copy import deepcopy
import pytest
from hedge_fund.market_research.paper_lab import initial,tick,check_state,MAX_ENTRIES,START
from hedge_fund.market_research.feeds import ASSETS,iso
NOW=datetime(2026,12,28,4,17,tzinfo=timezone.utc)

def report(at=NOW,closed=(),prices=None,direction='rising',partial=False):
    prices=prices or {'XAUUSD':3600.,'BTCUSD':49000.}
    def view(name,state):return {'model_name':name,'value':0.,'metadata':{'method':'AI','provider':'gemini-3.5-flash-lite','research_only':True,'abstained':False,'state':state}}
    return {'schema_version':2,'research_only':True,'mode':'research','ai_status':'stopped' if partial else 'ready','generated_at':iso(at),'expires_at':iso(at+timedelta(hours=4)), 'assets':{a:{'state':'closed' if a in closed else 'observed','facts':{'broker_quote':{'state':'closed' if a in closed else 'active','mid':prices[a],'spread':.1,'at':iso(at)},'completed_4h':{'live':a not in closed,'trend':direction,'rsi14':60}},'views':[view('market_structure',direction),view('market_stress','observed')]} for a in ASSETS}}

def test_two_new_entries_at_most_and_duplicate_tick():
    s,o=tick(initial(),report(),NOW);assert len(s['positions'])==2 and o['entries_today']==MAX_ENTRIES and s['cash']>=START*.49
    assert all(v['ready_for_review'] is False for v in o['evidence'].values())
    assert all(p['entry_cost']<=START*.25+.01 for p in s['positions'].values())
    same,x=tick(s,report(NOW+timedelta(minutes=1)),NOW+timedelta(minutes=1));assert same==s and x['state']=='duplicate_or_old'
    t=NOW+timedelta(hours=4);s2,o2=tick(s,report(t,direction='falling'),t);assert len(s2['positions'])==0 and len(o2['orders'])==2 and s2['entries_today']==2
    t+=timedelta(hours=4);s3,o3=tick(s2,report(t),t);assert not o3['orders'] and all('Daily entry cap'==v for v in o3['reasons'].values())

def test_closed_stale_partial_mixed_never_forces_trade():
    r=report(closed=('XAUUSD',),direction='mixed');s,o=tick(initial(),r,NOW);assert not o['orders'] and 'closed' in o['reasons']['XAUUSD']
    r=report(partial=True);s,o=tick(initial(),r,NOW);assert not o['orders']
    r=report();r['assets']['BTCUSD']['facts']['broker_quote']['at']=iso(NOW-timedelta(minutes=10));s,o=tick(initial(),r,NOW);assert s['entries_today']==1 and 'BTCUSD' not in s['positions']

def test_sampled_stop_exit_and_no_unrealistic_stop_price():
    s,_=tick(initial(),report(),NOW);t=NOW+timedelta(hours=4);r=report(t,prices={'XAUUSD':3000.,'BTCUSD':40000.});s,o=tick(s,r,t);assert s['stop_latched'] and not s['positions'] and all(v['kind']=='close' for v in o['orders']);assert s['totals']['BTCUSD']['pnl_usd']<0 and s['totals']['XAUUSD']['closed']==1;assert o['orders'][0]['exit_price']<3000
    t+=timedelta(hours=24);s,o=tick(s,report(t),t);assert not o['orders'] and s['stop_latched']

def test_future_or_old_report_fails_and_held_closed_asset_no_fake_nav():
    with pytest.raises(ValueError):tick(initial(),report(NOW-timedelta(hours=2)),NOW)
    with pytest.raises(ValueError):tick(initial(),report(NOW+timedelta(hours=2)),NOW)
    s,_=tick(initial(),report(),NOW);t=NOW+timedelta(hours=4);s,o=tick(s,report(t,closed=('XAUUSD',),direction='falling'),t);assert 'XAUUSD' in s['positions'] and o['virtual_nav_usd'] is None and o['totals']['BTCUSD']['closed']==1

def test_ict_day_reset_allows_new_entries_after_previous_day():
    s,_=tick(initial(),report(),NOW);t=NOW+timedelta(hours=4);s,_=tick(s,report(t,direction='falling'),t);t=NOW+timedelta(days=1);s,o=tick(s,report(t),t);assert len(o['orders'])==2 and s['entries_today']==2 and len(s['closed'])==2
