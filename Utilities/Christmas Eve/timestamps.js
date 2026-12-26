// Loads a service's chapter list on the timestamp server (Youtube Processing/osc_server.js,
// http://localhost:3671) and watches it until that stream is live. Run by xmas.py, which sends the service by stdin.
// - Never resets while the service before is live or its timings aren't pushed.
// - The server refetches its list when a stream goes live and falls back to the
//   local chapters.txt if GitHub fails, so that file holds the new list until
//   the new stream is live with the right list; then it is put back.
// - A reset while the new stream is live keeps the times already recorded.
const fs = require('fs'), { spawnSync } = require('child_process');
const { service, title: TITLE, folder, until } = JSON.parse(fs.readFileSync(0, 'utf8'));
const DIR = process.env.TS_DIR || '/Users/soundteam/Documents/Tech-Info/Youtube Processing';
const io = require('/Users/soundteam/Documents/Tech-Info/Youtube Processing/node_modules/socket.io-client');
const RAW = 'https://raw.githubusercontent.com/cju-media/tech-info/main/';
const LIVE = process.env.TS_LIVE || RAW + 'Youtube%20Processing/chapters.txt';
const WANT = process.env.TS_WANT || RAW + 'Worship%20Scripts/services/' + folder + '/chapters.txt';
const TEST = !!process.env.TS_DIR, TICK = TEST ? 1000 : 20000;
const END = new Date(until);
const LOCAL = DIR + '/chapters.txt', KEEP = __dirname + '/chapters-local-original.txt';
const log = (m) => console.log(new Date().toLocaleString('sv-SE'), m);
let last; const say = (m) => { if (m !== last) log(m); last = m; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const lines = (t) => t.split('\n').map((l) => l.trim()).filter(Boolean);
const STAMP = /^((?:\d{1,2}:)?\d{1,2}:\d{2})\s+/;
const items = (s) => [...s.past, ...s.upcoming].map((l) => l.replace(STAMP, ''));
const same = (a, b) => a.join('\n') === b.join('\n');
const secs = (t) => t.split(':').reduce((a, b) => a * 60 + +b, 0);
const get = async (u) => { try { const r = await fetch(u + '?t=' + Date.now(), { signal: AbortSignal.timeout(15000) }); return r.ok ? lines(await r.text()) : null; } catch { return null; } };

const sock = io(process.env.TS_SERVER || 'http://127.0.0.1:3671');
let st = null; sock.on('stateUpdate', (d) => { st = d; });
async function state() { st = null; sock.emit('requestState'); for (let i = 0; i < 150 && !st; i++) await sleep(100); return st; }

function restoreLocal() {
  if (fs.existsSync(KEEP)) { fs.copyFileSync(KEEP, LOCAL); fs.unlinkSync(KEEP); log('local chapters.txt put back'); }
}

async function reset(old, want, live) {
  const times = live ? old.past.map((x) => (x.match(STAMP) || [])[1]).filter(Boolean).slice(1) : [];
  log(`resetting (was "${old.title}")` + (times.length ? `, keeping times ${times.join(', ')}` : ''));
  sock.emit('resetState');
  await sleep(TEST ? 1500 : 6000);
  const now = await state();
  if (!now) return log('no answer after the reset, will check again');
  if (times.length && now.actualStartTime) {
    const start = Date.parse(now.actualStartTime);
    await sleep((1200 - (Date.now() - start) % 1000) % 1000);
    const el = Math.floor((Date.now() - start) / 1000);
    for (const x of times) { sock.emit('setTimingOffset', String(secs(x) - el)); sock.emit('nextTiming'); }
    sock.emit('setTimingOffset', String(old.timingOffsetSeconds));
    await sleep(TEST ? 1000 : 3000);
  }
  const s = await state();
  if (s) log(`now "${s.title}", ${same(items(s), want) ? `${service} list loaded` : `NOT the ${service} list yet`}; done: ${s.past.join(' | ')}`);
}

async function main() {
  let want = null, asked = false, saved = false, liveOk = 0;
  while (new Date() < END) {
    await sleep(TICK);
    want = want || await get(WANT);
    if (!want) { say(`waiting: cannot download the ${service} list`); continue; }
    const s = await state();
    if (!s) { say('waiting: the timestamp server is not answering'); continue; }
    const ended = s.title.startsWith('[Ended]'), isNew = s.title.includes(TITLE);
    if (!isNew && !ended) { say(`waiting: the server is still on "${s.title}"`); continue; }
    if (isNew && ended) return log(`the ${service} stream has ended, nothing more to do`);
    if (!saved) {
      if (!fs.existsSync(KEEP)) fs.copyFileSync(LOCAL, KEEP);
      fs.writeFileSync(LOCAL, want.join('\n')); saved = true;
      log(`local fallback copy now holds the ${service} list`);
    }
    const live = isNew && !!s.actualStartTime;
    if (same(items(s), want)) {
      if (live && ++liveOk < 2) continue;   // look twice: the server refetches as it goes live
      if (live) return log(`${service} stream is live with the ${service} list, finished; done: ${s.past.join(' | ')}`);
      say(`${service} list is loaded ("${s.title}"), watching until the stream goes live`);
      continue;
    }
    const pub = await get(LIVE);
    if (pub && !same(pub, want)) {
      say('waiting: GitHub still has the previous list published');
      if (!asked && !TEST) {
        asked = true;
        const r = spawnSync('/usr/bin/python3', ['/Users/soundteam/Documents/Tech-Info/Utilities/Scheduling/launchd/dispatch_workflow.py', 'service_titles_checker.yml'], { encoding: 'utf8' });
        log('asked GitHub to publish it: ' + (r.stdout + r.stderr).trim().split('\n').pop());
      }
      continue;
    }
    liveOk = 0;
    await reset(s, want, live); last = null;
  }
  log('FAILED: gave up');
}
main().catch((e) => { log('FAILED: ' + e); process.exitCode = 1; }).finally(() => { restoreLocal(); sock.close(); setTimeout(() => process.exit(), 300); });
