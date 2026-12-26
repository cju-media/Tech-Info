// Prints the ATEM's streaming key as JSON for check_stream_key.py, which keeps it out of the log.
// Reads only; changes nothing on the ATEM. ATEM_LIB is the atem-connection package on this Mac.
const { Atem } = require(process.env.ATEM_LIB)
const atem = new Atem()
atem.on('error', () => {})
atem.connect(process.env.ATEM_IP)
let tries = 0
const timer = setInterval(() => {
  const streaming = atem.state && atem.state.streaming
  const ready = streaming && streaming.service
  if (!ready && ++tries < 60) return
  clearInterval(timer)
  process.stdout.write('\n' + JSON.stringify({ key: ready ? streaming.service.key || '' : null }) + '\n', () => {
    Promise.race([atem.disconnect(), new Promise((r) => setTimeout(r, 1000))]).then(() => process.exit(0), () => process.exit(0))
  })
}, 1000)
