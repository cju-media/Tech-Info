import json, os, sys, time, requests
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, 'Youtube Processing')
import timestamps_from_audio as t
ct = t.ct
V = 'DK7LKM5XjcM'
def one(job):
    a, b, prompt = job
    s = time.time()
    body = {'contents': [{'parts': [t.clip(V, a, b), {'text': prompt}]}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json', 'mediaResolution': 'MEDIA_RESOLUTION_LOW'}}
    try:
        r = requests.post(ct.GEMINI_URL, headers={'x-goog-api-key': os.environ['GEMINI_API_KEY']}, json=body, timeout=240)
        if not r.ok: return job, f'{r.status_code} {r.text[:500]}', time.time() - s
        d = r.json()
        return job, json.dumps(d.get('usageMetadata', {}).get('totalTokenCount')) + '\n' + ''.join(p.get('text', '') for p in d['candidates'][0]['content']['parts'] if not p.get('thought')), time.time() - s
    except Exception as e:
        return job, type(e).__name__, time.time() - s
jobs = [(a, b, t.LISTEN_PROMPT) for a, b in [(4380, 4560), (4430, 4590), (1470, 1890), (1590, 1900), (2690, 2830), (2660, 2930)]]
with ThreadPoolExecutor(4) as pool:
    for (a, b, _), out, secs in pool.map(one, jobs):
        print(f'=== {ct.stamp(a)} to {ct.stamp(b)} ({secs:.0f}s)\n{out}', flush=True)
