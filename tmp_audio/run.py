import json,os,sys,tempfile,io
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,'Youtube Processing')
import timestamps_from_audio as ta, check_timestamps as ct
d=json.load(open('Youtube Processing/service_streams.json'))
def one(k):
    s=d[k][0]; names=[n for _,n in s['chapters']]; truth={n:t for t,n in s['chapters']}; out=['===== '+k]
    mo,da,_=k.split('-')
    with tempfile.TemporaryDirectory() as f:
        words=ct.fetch_captions(s['id'],f) or []; levels=ct.fetch_levels(s['id'],f)
    out.append(f'WORDS {len(words)} LEVELS {len(levels)} DEAD {ta.dead_stretches(levels)}')
    quiet=ct.quiet_gaps(levels); out+=['TRANSCRIPT',ct.transcript(words,quiet),'ENDTRANSCRIPT']
    if not words: return '\n'.join(out)
    try:
        for at,n,why in ta.times_from_captions(names,words,quiet,ct.fetch_program(f'2026-{int(mo):02d}-{int(da):02d}')):
            out.append(f"RES {k} pressed {ct.stamp(truth[n])} audio {ct.stamp(at) if at is not None else None} diff {round(at-truth[n]) if at is not None else None} | {n[:45]} | {why}")
    except BaseException as e: out.append(f'GEMINI {type(e).__name__} {e}')
    return '\n'.join(out)
with ThreadPoolExecutor(2) as p:
    for r in p.map(one,('12-20-26','12-6-26')): print(r,flush=True)
print('TOKENS',ta.Tokens.used)
