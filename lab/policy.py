"""Offline budget and loop findings. Never stops execution or mutates Hermes."""
from collections import Counter
from decimal import Decimal


def allocate(fixed_monthly, currency, weights):
    """Monthly fixed spend allocated by an explicitly chosen nonnegative weight.
    No implication for marginal spend, provider prices, or quota. Unrounded decimals.
    """
    cost=Decimal(fixed_monthly)
    if not cost.is_finite() or cost<0 or not currency.isascii() or not currency.isalpha() or not currency.isupper() or len(currency)!=3: raise ValueError('invalid monetary unit')
    if any(type(x) is not int or x<0 for x in weights.values()): raise ValueError('invalid weights')
    total=sum(weights.values())
    return {'method':'proportional user-supplied weights','currency':currency,'allocated_estimate':{k:str(cost*v/total) if total else None for k,v in weights.items()},'unallocated':str(cost) if not total else '0','observed_quota':None,'actual_marginal':None}


def inspect(events,limits):
    """Input: one deduplicated attempt per event; opaque IDs, no arguments or output.
    Attribute resources to all three independent budget scopes; never add scopes together.
    """
    spent=Counter(); missing=Counter(); repeats=Counter(); findings=[]
    for e in events:
        scopes=[('global','*'),('profile',e.get('profile')),('task',e.get('task'))]
        n=e.get('tokens')
        if n is not None and (type(n) is not int or n<0): raise ValueError('invalid token total')
        for s in scopes:
            if n is None: missing[s]+=1
            else: spent[s]+=n
        keys=('profile','task','tool','args_hmac','result_hmac','state_version')
        if e.get('failed') is True and all(e.get(k) for k in keys):
            key=tuple(e[k] for k in keys); repeats[key]+=1
            if repeats[key]==3: findings.append({'kind':'repeated unchanged failure','profile':key[0],'task':key[1],'tool':key[2],'evidence':'three matching failed calls at same state version','action':'inspect; retry may be intentional','policy_version':1})
    budgets=[]
    for s,cap in limits.items():
        if type(cap) is not int or cap<0: raise ValueError('invalid budget')
        budgets.append({'scope':s,'known_tokens':spent[s],'missing_events':missing[s],'limit':cap,'status':'warning' if spent[s]>=cap else 'partial' if missing[s] else 'below','enforcement':False})
    return {'budgets':budgets,'loop_findings':findings,'mode':'recommend'}
