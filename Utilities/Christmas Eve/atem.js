// Sets the main ATEM's next recording name and stream key. Run by xmas.py, which sends the plan by stdin.
// Never changes the name while recording or the key while streaming: it waits until that stops. Always goes
// by the latest row whose time has come. Only the last 4 characters of a key are logged.
const { Atem } = require(process.env.ATEM_LIB || '/Users/soundteam/Documents/FCCLA-Shorts-Stream/atem-status-server/node_modules/atem-connection')
const STATUS = process.argv[2] === 'status'   // only prints idle or recording, for copy_to_nas.py
const { rows, until } = STATUS ? {} : JSON.parse(require('fs').readFileSync(0, 'utf8'))
const TICK = Number(process.env.TICK || 2000), IDLE = 1
const mask = (k) => (k ? '...' + k.slice(-4) : '(none)')
const log = (m) => console.log(new Date().toLocaleString('sv-SE'), m)
let said = ''
const say = (m) => { if (m !== said) log(m); said = m }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function status() {
  const atem = new Atem()
  const done = (word) => { console.log('STATUS ' + word); process.exit(0) }
  atem.on('error', () => {})
  atem.on('connected', () => {
    const s = atem.state.recording && atem.state.recording.status
    done(!s ? 'unknown' : s.state === 0 ? 'idle' : 'recording')
  })
  atem.connect(process.env.ATEM_IP || '192.168.112.23')
  setTimeout(() => done('unknown'), 15000)
}

async function main() {
  const atem = new Atem()
  let up = false
  atem.on('connected', () => { up = true })
  atem.on('disconnected', () => { up = false })
  atem.on('error', (e) => log('ATEM error: ' + e))
  await atem.connect(process.env.ATEM_IP || '192.168.112.23')
  for (;;) {
    await sleep(TICK)
    if (new Date() >= new Date(until)) throw new Error('gave up: the plan has ended')
    const want = rows.filter((r) => new Date() >= new Date(r.from)).pop()
    if (!up) { say('waiting for the ATEM to answer'); continue }
    const rec = atem.state.recording, str = atem.state.streaming
    if (!rec || !rec.properties || !str || !str.service || !str.status) { say('waiting for the ATEM settings'); continue }
    const nameOk = !want.recording || rec.properties.filename === want.recording
    const keyOk = !want.key || str.service.key === want.key
    if (nameOk && keyOk) {
      log(`confirmed: ${want.recording ? `next recording is "${want.recording}", ` : ''}stream key is ${mask(str.service.key)} (${want.keyName})`)
      break
    }
    const wait = []
    if (!nameOk) {
      if (rec.status && rec.status.state === 0) {
        log(`changing the name "${rec.properties.filename}" to "${want.recording}"`)
        await Promise.race([atem.setRecordingSettings({ filename: want.recording }), sleep(3000)])
      } else wait.push('recording')
    }
    if (!keyOk) {
      if (str.status.state === IDLE) {
        log(`changing the key ${mask(str.service.key)} to ${mask(want.key)} (${want.keyName})`)
        await Promise.race([atem.setStreamingService({ key: want.key }), sleep(3000)])
      } else wait.push('streaming')
    }
    if (wait.length) say(`waiting for the ATEM to stop ${wait.join(' and ')}`)
  }
  await Promise.race([atem.disconnect(), sleep(1000)])
}
if (STATUS) status()
else main().then(() => process.exit(0), (e) => { log('FAILED: ' + e.message); process.exit(1) })
