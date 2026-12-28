// A worker that breaks the rules of a turn, for rust.test.mjs. It asks `quantity` times: first for what it was
// told, then for 'beta'. It claims a match whatever it got.
import { Socket } from 'node:net'
import { Worker } from '../../../sdk/js/client.mjs'

const host = await Worker.open(new Socket({ fd: 4 }))
process.once('disconnect', () => process.exit(0))
process.on('message', async ({ handle, resource, quantity }) => {
  for (const name of [resource, 'beta'].slice(0, quantity)) {
    await host.assignment(handle).storage(name).read().catch(() => {})
  }
  process.send({ matchesEast: true })
})
process.send({ ready: true })
