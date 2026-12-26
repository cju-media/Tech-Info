import json,os,sys,tempfile
sys.path.insert(0,'Youtube Processing')
import timestamps_from_audio as ta, check_timestamps as ct
d=json.load(open('Youtube Processing/service_streams.json'))
for k in ('11-22-26','11-29-26'):
    s=d[k][0]; names=[n for _,n in s['chapters']]; y,m,q=2026,*k.split('-')[:2]
    print('=====',k,flush=True); print('\n'.join('ITEM '+n for n in names))
    with tempfile.TemporaryDirectory() as f:
        words=ct.fetch_captions(s['id'],f) or []; levels=ct.fetch_levels(s['id'],f)
    print('WORDS',len(words),'LEVELS',len(levels))
    if levels:
        r=sorted(levels); print('PCT',[r[int(len(r)*p)] for p in (0,.001,.01,.05,.12,.5,.9)],'DEAD',ta.dead_stretches(levels))
    quiet=ct.quiet_gaps(levels)
    print('TRANSCRIPT'); print(ct.transcript(words,quiet)); print('ENDTRANSCRIPT')
    if k=='11-29-26': 
        try: 
            for r in ta.times_from_captions(names,words,quiet,ct.fetch_program('2026-'+k[:5])): print('RES',r)
            print(ta.Tokens.used)
        except BaseException as e: print('GEMINI',type(e).__name__,e)
