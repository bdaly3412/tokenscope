"""Paired local callback timing, synthetic metadata, no provider calls. Not end-to-end latency."""
import json, statistics, tempfile, time
from pathlib import Path
from tokenscope.observer import Observer
from tokenscope.core import summary


def run(n=80):
    times={0:[],1:[]}
    with tempfile.TemporaryDirectory() as d:
        db=Path(d)/'metrics'; obs=Observer(db); callbacks=[lambda **kw:None,obs.callback('post_api_request')]
        try:
            for i in range(n):
                payload={'api_request_id':f'bench-{i}','started_at':1700000000+i,'ended_at':1700000001+i,'provider':'fixture','model':'fixture','usage':{'prompt_tokens':21,'output_tokens':8}}
                for a in (i%2,1-i%2):
                    start=time.perf_counter_ns();callbacks[a](**payload);times[a].append(time.perf_counter_ns()-start)
        finally: drained=obs.close()
        captured=summary(db)['requests'];assert drained and captured==n
    deltas=[b-a for a,b in zip(times[0],times[1])];return {'measurement':'callback enqueue vs noop; excludes background IO and end-to-end host latency','paired_trials':n,'captured_after_drain':captured,'median_paired_delta_ns':statistics.median(deltas),'p95_paired_delta_ns':sorted(deltas)[int(.95*n)-1],'production_overhead_percent':None}

if __name__=='__main__':print(json.dumps(run(),indent=2))
