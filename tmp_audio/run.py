import json,os,sys,subprocess,base64
sys.path.insert(0,'Youtube Processing')
import timestamps_from_audio as ta, check_timestamps as ct
d=json.load(open('Youtube Processing/service_streams.json'))
for k,iso in (('11-29-26','2026-11-29'),('12-20-26','2026-12-20'),('12-13-26','2026-12-13')):
    if sys.argv[1:] and k not in sys.argv[1:]: continue
    s=d[k][0]; ta.Tokens.used={'in':0,'out':0}
    truth={n:t for t,n in s['chapters']}; names=[n for _,n in s['chapters']]
    dur=max(truth.values())+90
    print('=====',k,flush=True)
    try: rows,notes,log=ta.find_times(s['id'],names,dur,ct.fetch_program(iso))
    except Exception as e: print('FAILED',type(e).__name__,e); continue
    for l in log: print('LOG',ct.stamp(l[0]),*l[1:],sep=' | ')
    for at,n,why in rows: print('RES',k,ct.stamp(truth[n]),ct.stamp(at) if at is not None else None,'diff',None if at is None else round(at-truth[n]),'|',n[:50],'|',why)
    print('NOTES',notes); print('TOKENS',k,ta.Tokens.used,flush=True)
# audio failure cases
if not sys.argv[1:]:
    subprocess.run(['ffmpeg','-y','-v','error','-f','lavfi','-i','anullsrc=r=16000:cl=mono','-t','600','-b:a','32k','s.mp3'],check=True)
    subprocess.run(['ffmpeg','-y','-v','error','-f','lavfi','-i','anoisesrc=r=16000:a=0.002','-t','600','-b:a','32k','n.mp3'],check=True)
    for f in ('s.mp3','n.mp3'):
        b={'inline_data':{'mime_type':'audio/mp3','data':base64.b64encode(open(f,'rb').read()).decode()}}
        try:
            r=ta.ask([b,{'text':ta.LISTEN_PROMPT}]); print('SILENT',f,r)
            print('CHECK',ta.check_sound(ta.read_entries(r,0,600),600))
        except Exception as e: print('SILENT',f,type(e).__name__,e)
    try: print('MISSING',ta.listen('aaaaaaaaaaa',600))
    except Exception as e: print('MISSING',type(e).__name__,e)
