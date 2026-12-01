// Discover the identity of this workspace's own OneBot session after its first QR scan.
const {createRequire} = require('node:module')
const {resolve} = require('node:path')
const bridgeRequire = createRequire(resolve('package.json'))
const WebSocket = bridgeRequire('ws')
const socket = new WebSocket(process.env.NAPCAT_ONEBOT_WS_URL, {
  headers:{Authorization:'Bearer '+process.env.ONEBOT_ACCESS_TOKEN},
  handshakeTimeout:5000
})
const deadline = setTimeout(() => process.exit(1),10000)
socket.on('error', () => process.exit(1))
socket.on('open', () => socket.send(JSON.stringify({action:'get_login_info',params:{},echo:'identity'})))
socket.on('message', bytes => {
  const response = JSON.parse(bytes)
  if (response.echo !== 'identity' || response.status !== 'ok') return
  const id=String(response.data?.user_id || '')
  if (!/^\d{5,15}$/.test(id)) return
  clearTimeout(deadline)
  process.env.QQ_ACCOUNT_ID=id
  socket.close()
  bridgeRequire('./lib/runtime.js')
})
