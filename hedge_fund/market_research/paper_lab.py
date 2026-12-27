"""Persistent forward paper experiment, isolated from all real brokers.

The separate private lab stores the state. This module is deterministic:
validated research observations may qualify a hypothetical long entry, but
never override risk or generate real orders. A fixed rule is measured, not
retuned after every outcome. One tick per UTC 4H bucket; two entries per ICT day.
"""
from __future__ import annotations
import argparse,json,math
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from pathlib import Path
from hedge_fund.brokers.sim import SimBroker
from hedge_fund.brokers.models import Order
from hedge_fund.risk.limits import RiskLimits,apply_limits
from .feeds import ASSETS,iso,ts,number
from .simulation import LOT

VERSION=1
STRATEGY='paper-v1: rising 4H + rising validated AI structure; stress analysis available'
START=10000.0
MAX_ENTRIES=2
MAX_HISTORY=200
STOP_DISTANCE=.01
MAX_AGE=timedelta(hours=24)
EXTRA_COST=.0005
LIMITS=RiskLimits(max_position_pct=.25,max_gross_exposure=.5,max_net_exposure=.5,max_drawdown_pct=.05)
ICT=timezone(timedelta(hours=7))

def initial()->dict:
    return {'schema_version':VERSION,'paper_only':True,'strategy':STRATEGY,'revision':0,'last_bucket':None,'last_at':None,
            'cash':START,'positions':{},'peak':START,'max_drawdown_pct':0.,'stop_latched':False,'day':None,'entries_today':0,
            'closed':[],'totals':{s:{'closed':0,'wins':0,'pnl_usd':0.,'exit_days':[]} for s in ASSETS},'last_summary':None}

def check_state(s:dict)->None:
    if (not isinstance(s,dict) or s.get('schema_version')!=VERSION or s.get('paper_only') is not True or s.get('strategy')!=STRATEGY
        or type(s.get('revision')) is not int or s['revision']<0 or not number(s.get('cash'),0,1e9) or not number(s.get('peak'),1,1e9)
        or not number(s.get('max_drawdown_pct'),0,100) or type(s.get('stop_latched')) is not bool or not isinstance(s.get('positions'),dict)
        or set(s['positions'])-set(ASSETS) or not isinstance(s.get('closed'),list) or len(s['closed'])>MAX_HISTORY
        or type(s.get('entries_today')) is not int or not 0<=s['entries_today']<=MAX_ENTRIES or set(s.get('totals',{}))!=set(ASSETS)):
        raise ValueError('Invalid paper state')
    if s['revision'] and (type(s.get('last_bucket')) is not int or not isinstance(s.get('last_at'),str)):
        raise ValueError('Invalid paper state timestamp')
    for asset,p in s['positions'].items():
        if not isinstance(p,dict) or type(p.get('lots')) is not int or not 0<p['lots']<=10**8 or not number(p.get('entry_cost'),0.01,1e9) or not number(p.get('entry_price'),1,1e7) or not number(p.get('stop_price'),0.01,p['entry_price']) or not isinstance(p.get('entry_at'),str):
            raise ValueError('Invalid paper position')
        ts(p['entry_at'])
    for v in s['totals'].values():
        if not isinstance(v,dict) or type(v.get('closed')) is not int or type(v.get('wins')) is not int or not 0<=v['wins']<=v['closed'] or not number(v.get('pnl_usd'),-1e9,1e9) or not isinstance(v.get('exit_days'),list) or len(v['exit_days'])>3660 or any(not isinstance(d,str) or len(d)!=10 for d in v['exit_days']):raise ValueError('Invalid paper totals')

def active_quote(asset:dict,now:datetime,generated:datetime)->dict|None:
    q=asset.get('facts',{}).get('broker_quote');
    if not q or q.get('state')!='active' or not number(q.get('mid'),1,1e7) or not number(q.get('spread'),0,q['mid']*.02):return None
    try:at=ts(q['at'])
    except (KeyError,ValueError):return None
    if not now-timedelta(minutes=5)<=at<=now+timedelta(minutes=1) or not generated-timedelta(minutes=5)<=at<=generated+timedelta(minutes=1):return None
    return q

def accepted_view(asset:dict,name:str)->dict|None:
    for v in asset.get('views',[]):
        m=v.get('metadata',{})
        if v.get('model_name')==name and m.get('method')=='AI' and m.get('provider')=='gemini-3.5-flash-lite' and m.get('research_only') is True and m.get('abstained') is False:
            return m
    return None

def qualify(asset:dict,report:dict)->bool:
    bar=asset.get('facts',{}).get('completed_4h',{});a=accepted_view(asset,'market_structure');b=accepted_view(asset,'market_stress')
    return bool(report.get('ai_status')=='ready' and asset.get('state')=='observed' and bar.get('live') is True and bar.get('trend')=='rising' and number(bar.get('rsi14'),50,75) and a and a.get('state')=='rising' and b and b.get('state') in ('observed','mixed'))

def report_mark(report:dict,now:datetime)->tuple[datetime,int]:
    if report.get('schema_version')!=2 or report.get('research_only') is not True or report.get('mode')!='research' or set(report.get('assets',{}))!=set(ASSETS):raise ValueError('Invalid research report')
    generated=ts(report['generated_at']);expires=ts(report['expires_at'])
    if not now-timedelta(minutes=10)<=generated<=now+timedelta(minutes=1) or expires<=now:raise ValueError('Research not fresh')
    return generated,int(generated.timestamp()//14400)

def tick(state:dict,report:dict,now:datetime)->tuple[dict,dict]:
    check_state(state);generated,bucket=report_mark(report,now)
    if state['last_bucket'] is not None and bucket<=state['last_bucket']:
        return state,{'state':'duplicate_or_old','paper_only':True,'revision':state['revision'],'orders':[]}
    s=deepcopy(state);day=generated.astimezone(ICT).date().isoformat()
    if s['day']!=day:s['day']=day;s['entries_today']=0
    quotes={a:active_quote(report['assets'][a],now,generated) for a in ASSETS};orders=[];reasons={}
    # Restore the upstream *in-memory* simulated broker using actual previous
    # simulated purchase costs; no execution endpoint or account is configured.
    broker=SimBroker(s['cash']+sum(p['entry_cost'] for p in s['positions'].values()))
    for a,p in s['positions'].items():broker.place_order(Order(ticker=a,side='buy',quantity=p['lots'],price=p['entry_cost']/p['lots']))
    if abs(broker.cash()-s['cash'])>1e-5:raise ValueError('Paper restore mismatch')
    def nav():
        if any(not quotes[a] for a in s['positions']):return None
        return broker.cash()+sum(p.shares*LOT[a]*quotes[a]['mid'] for a,p in broker.positions().items())
    def mark_drawdown():
        n=nav()
        if n is not None:
            s['peak']=max(s['peak'],n);dd=max(0.,(s['peak']-n)/s['peak']);s['max_drawdown_pct']=max(s['max_drawdown_pct'],dd*100)
            if dd>=LIMITS.max_drawdown_pct:s['stop_latched']=True
        return n
    mark_drawdown()
    # Exits are never blocked by the entry cap. Stops are sampled at the next
    # actual reference observation, not fabricated guaranteed stop fills.
    for a,p in list(s['positions'].items()):
        q=quotes[a]
        if not q:reasons[a]='Held; fresh quote unavailable';continue
        bar=report['assets'][a].get('facts',{}).get('completed_4h',{})
        age=generated-ts(p['entry_at']);why='drawdown stop' if s['stop_latched'] else 'sampled stop' if q['mid']<=p['stop_price'] else '24h time exit' if age>=MAX_AGE else 'falling completed structure' if bar.get('live') is True and bar.get('trend')=='falling' else None
        if not why:reasons[a]='Held';continue
        price=(q['mid']-q['spread']/2-q['mid']*EXTRA_COST)*LOT[a]
        fill=broker.place_order(Order(ticker=a,side='sell',quantity=p['lots'],price=price));proceeds=fill.price*fill.quantity;pnl=proceeds-p['entry_cost'];s['positions'].pop(a)
        row={'asset':a,'entry_at':p['entry_at'],'exit_at':q['at'],'lots':p['lots'],'entry_price':p['entry_price'],'exit_price':round(fill.price/LOT[a],8),'pnl_usd':round(pnl,8),'exit_reason':why};s['closed'].append(row);total=s['totals'][a];total['closed']+=1;total['wins']+=int(pnl>0);total['pnl_usd']=round(total['pnl_usd']+pnl,8);total['exit_days']=sorted(set(total['exit_days']+[day]))[-3660:];orders.append({'kind':'close',**row});reasons[a]=why
    equity=mark_drawdown()
    for a in ASSETS:
        if a in s['positions']:continue
        if any(o['kind']=='close' and o['asset']==a for o in orders):continue
        q=quotes[a]
        if not q:reasons[a]='Market closed or quote stale';continue
        if s['stop_latched'] or equity is None or equity<=0:reasons[a]='Risk stop or incomplete portfolio mark';continue
        if s['entries_today']>=MAX_ENTRIES:reasons[a]='Daily entry cap';continue
        if not qualify(report['assets'][a],report):reasons[a]='No qualifying observed setup';continue
        price=(q['mid']+q['spread']/2+q['mid']*EXTRA_COST)*LOT[a]
        held={k:p['lots']*LOT[k]*quotes[k]['mid']/equity for k,p in s['positions'].items()};gross_left=max(0.,LIMITS.max_gross_exposure-sum(held.values()))
        weight=apply_limits({a:min(LIMITS.max_position_pct,gross_left)},LIMITS).weights[a]
        target=min(equity*weight,broker.cash(),equity*.005/STOP_DISTANCE)
        lots=int(target/price)
        if lots<=0:reasons[a]='Risk/cash cap; no fill';continue
        fill=broker.place_order(Order(ticker=a,side='buy',quantity=lots,price=price));cost=fill.price*fill.quantity
        pos={'lots':lots,'entry_at':q['at'],'entry_price':round(fill.price/LOT[a],8),'entry_cost':round(cost,8),'stop_price':round(q['mid']*(1-STOP_DISTANCE),8)};s['positions'][a]=pos;s['entries_today']+=1;orders.append({'kind':'open','asset':a,**pos});reasons[a]='Illustrative rule met';equity=mark_drawdown()
    if broker.cash() < -1e-6:raise ValueError('Paper account negative cash')
    s['cash']=round(max(0.,broker.cash()),8);s['closed']=s['closed'][-MAX_HISTORY:];s['last_bucket']=bucket;s['last_at']=iso(generated);s['revision']+=1
    evidence={a:{'closed':v['closed'],'distinct_exit_days':len(v['exit_days']),'win_rate_pct':round(100*v['wins']/v['closed'],1) if v['closed'] else None,'average_net_pnl_usd':round(v['pnl_usd']/v['closed'],2) if v['closed'] else None,'ready_for_review':v['closed']>=30 and len(v['exit_days'])>=20} for a,v in s['totals'].items()}
    equity=mark_drawdown();summary={'state':'paper_tick','paper_only':True,'strategy':STRATEGY,'revision':s['revision'],'as_of':iso(generated),'ict_day':day,'entries_today':s['entries_today'],'max_entries':MAX_ENTRIES,'virtual_cash_usd':round(s['cash'],2),'virtual_nav_usd':round(equity,2) if equity is not None else None,'max_drawdown_pct':round(s['max_drawdown_pct'],3),'stop_latched':s['stop_latched'],'positions':s['positions'],'orders':orders,'reasons':reasons,'totals':s['totals'],'evidence':evidence,'learning':'Record outcomes by asset. No automatic strategy retuning; review only after at least 30 closed trades per asset across at least 20 days. Sampled exits may gap; no real execution.'};s['last_summary']=summary
    check_state(s);return s,summary

def main():
    p=argparse.ArgumentParser();p.add_argument('--report',type=Path,required=True);p.add_argument('--state-in',type=Path,required=True);p.add_argument('--state-out',type=Path,required=True);p.add_argument('--summary-out',type=Path,required=True);p.add_argument('--initialize',action='store_true');a=p.parse_args()
    if a.state_in.exists():state=json.loads(a.state_in.read_text())
    elif a.initialize:state=initial()
    else:p.error('Missing private state; explicit initialization required')
    updated,summary=tick(state,json.loads(a.report.read_text()),datetime.now(timezone.utc));
    for path,val in [(a.state_out,updated),(a.summary_out,summary)]:
        path.write_text(json.dumps(val,allow_nan=False,indent=2));path.chmod(0o600)
    print(json.dumps({'paper_status':summary['state'],'revision':updated['revision'],'entries_today':updated['entries_today'],'orders':len(summary['orders'])}))
if __name__=='__main__':main()
