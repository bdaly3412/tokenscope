"""Run: python -m benchmarks.offline. No network or AI calls. Paired deterministic microbenchmark."""
import json, secrets, tempfile, time, statistics
from pathlib import Path
from tokenscope.lab.artifacts import Artifacts


def run(trials=21):
    arms={k:[] for k in ('raw','artifact')}; sizes={}; successes={k:0 for k in arms}
    with tempfile.TemporaryDirectory() as d:
        store=Artifacts(Path(d)/'objects',('benchmark','fixture','job'),secrets.token_bytes(32))
        for i in range(trials):
            lines=[f'step {n}: check complete' for n in range(440)]; error=f'ERROR E{i:04} src/check.py:71 exit code 3'; lines[127]=error
            raw=('\n'.join(lines)+'\n').encode()
            for arm in (('raw','artifact') if i%2==0 else ('artifact','raw')):
                start=time.perf_counter_ns()
                if arm=='raw': shown=raw
                else:
                    info=store.put(raw,approved=True); shown=json.dumps(info).encode(); assert store.get(info['artifact'])==raw
                ok=error.encode() in shown; elapsed=time.perf_counter_ns()-start
                successes[arm]+=int(ok); arms[arm].append(elapsed); sizes.setdefault(arm,[]).append(len(shown))
    return {'workload':'log-error-anchor-v1','evidence':'offline deterministic fixture, not model or task savings','paired_trials':trials,'live_experiment_budget':0,'correctness':'preserve full diagnostic; artifact arm additionally verifies byte-for-byte recovery','arms':{k:{'passed':successes[k],'median_visible_bytes':statistics.median(sizes[k]),'median_ns':statistics.median(v),'min_ns':min(v),'max_ns':max(v)} for k,v in arms.items()}}

if __name__=='__main__': print(json.dumps(run(),indent=2))
