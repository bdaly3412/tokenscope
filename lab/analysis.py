"""Deterministic shadow analysis over caller-supplied, scoped metadata."""
from dataclasses import dataclass
from collections import Counter,defaultdict
from statistics import median
import math

@dataclass(frozen=True)
class Part:
    fingerprint: str  # scoped HMAC from insertion point; not content
    source: str       # semantic origin, independent of transport location
    tokens: int       # local estimate, not billing


def analyse(requests, historical_remaining=(), recovery_cost=None):
    """Each request is an ordered sequence of Part occurrences. Distinct physical copies count.
    Reuse the same semantic identity when a tool result moves into history. Do not submit
    both a transport wrapper and its children. Unknown future costs disable net recommendations.
    """
    retained=defaultdict(list); changes=[]; previous=None
    for n,req in enumerate(requests):
        vector=[]; measured=Counter()
        for p in req:
            if type(p.tokens) is not int or p.tokens<0: raise ValueError('invalid estimate')
            k=(p.source,p.fingerprint); vector.append(k); measured[k]+=p.tokens
        for k,t in measured.items(): retained[k].append((n,t))
        if previous is not None:
            at=next((i for i,(a,b) in enumerate(zip(previous,vector)) if a!=b),min(len(previous),len(vector)))
            if at<len(previous): changes.append({'request':n,'first_changed_index':at,'old_source':previous[at][0],'new_source':vector[at][0] if at<len(vector) else None,'attribution':'local prefix change, not a confirmed provider cache miss'})
        previous=vector
    history=list(historical_remaining)
    if any(type(i) is not int or i<0 for i in history): raise ValueError('invalid remaining-step observations')
    if recovery_cost is not None and (not math.isfinite(recovery_cost) or recovery_cost<0): raise ValueError('invalid penalty')
    out=[]
    for (source,fingerprint),samples in retained.items():
        total=sum(t for _,t in samples); initial=samples[0][1]; last,t=samples[-1]
        forecast=t*median(history) if history and last==len(requests)-1 else None
        out.append(dict(source=source,fingerprint=fingerprint,initial_estimate=initial,repeated_estimate=total-initial,historical_estimate=total,requests_present=len(samples),forecast_token_exposures=forecast,history_n=len(history),net_token_equivalent=None if forecast is None or recovery_cost is None else forecast-recovery_cost))
    return {'components':sorted(out,key=lambda x:-x['repeated_estimate']),'prefix_changes':changes,'mode':'shadow','measured_savings':None}


def route(candidates, *, allowed, required, manual=None, affinity=None, min_trials=10):
    """Never executes a route. Caller supplies trusted profile allowlist and known headroom."""
    if manual is not None: return {'route':manual,'decision':'preserve manual selection; no execution'}
    eligible=[r for r in candidates if r['name'] in allowed and set(required)<=set(r['capabilities']) and r.get('budget_ok') is True and r['trials']>=min_trials and 0<r['successes']<=r['trials'] and r['tokens_all_attempts']>=0]
    if not eligible: return {'route':None,'decision':'abstain: insufficient eligible evidence'}
    # Compare only best observed quality tier; use affinity to break ties.
    best=min(eligible,key=lambda r:(-r['successes']/r['trials'],r['tokens_all_attempts']/r['successes'],r['name']!=affinity,r['name']))
    return {'route':best['name'],'decision':'advisory only','sample_size':best['trials']}
