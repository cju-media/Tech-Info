import json,sys
sys.path.insert(0,'Youtube Processing')
import timestamps_from_audio as ta, check_timestamps as ct, update_youtube_stream as u
s=json.load(open('Youtube Processing/service_streams.json'))['12-20-26'][0]; c=s['chapters']; truth={n:t for t,n in c}
prog=ct.fetch_program('2026-12-20')
def show(tag,rows):
    for at,n,why in rows: print('RES',tag,ct.stamp(truth[n]),ct.stamp(at) if at is not None else None,None if at is None else round(at-truth[n]),'|',n[:42],'|',why)
    print('TOKENS',tag,ta.Tokens.used,flush=True)
w=ta.captions_from_api(u.get_youtube_service(),s['id']); print('API WORDS',len(w),w[:5])
if w: 
    try: show('captions',ta.times_from_captions([n for _,n in c],w,[],prog))
    except Exception as e: print('CAPFAIL',type(e).__name__,e)
ta.Tokens.used={'in':0,'out':0}
names=[n for t,n in c if t<3000]
try:
    rows,notes,log=ta.find_times(s['id'],names,3150,prog)
    for l in log: print('LOG',ct.stamp(l[0]),*l[1:],sep=' | ')
    show('listen',rows); print(notes)
except Exception as e: print('LISTENFAIL',type(e).__name__,e,ta.Tokens.used)
