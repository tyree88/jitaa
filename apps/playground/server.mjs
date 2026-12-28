import {fileURLToPath} from 'node:url'
import { createServer } from 'node:http'
import next from 'next'
import { cardPath } from './runtime/inventory-agent.mjs'
import { playground } from './runtime/api.mjs'

const hostname = '127.0.0.1'
const port = Number(process.env.PORT || 3100)
const app = next({ dev: process.argv.includes('--dev'), hostname, port })
await app.prepare()
const render = app.getRequestHandler()
const listeners = []
export function serve(port, createRun) {
  const origin = 'http://' + hostname + ':' + port
  const api = playground(origin, createRun)
  const feedFile=port===3100?fileURLToPath(new URL('../../.scratch/operations/feeds.sqlite',import.meta.url)):undefined
  const operations = playground(origin, undefined, '/ops',feedFile)
  const server = createServer(async (req, res) => {
    const live = req.url===cardPath || req.url.startsWith('/ops/')
    if (!live && !req.url.startsWith('/play/')) return render(req, res)
    if (['/play/workloads','/play/research'].includes(req.url)) {
      res.writeHead(404)
      return res.end()
    }
    try {
      await (live ? operations : api).handle(req, res)
    } catch {
      if (!res.headersSent) res.writeHead(500)
      res.end()
    }
  })
  server.listen(port, hostname, () => console.log('Operations running at', origin))
  listeners.push({ server, api, operations })
}
serve(port)

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, async () => {
    for (const { server, api, operations } of listeners) {
      server.close()
      await Promise.all([api.close(),operations.close()])
    }
    await app.close()
    process.exit()
  })
}
