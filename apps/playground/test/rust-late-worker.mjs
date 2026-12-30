// A worker that keeps asking after its turn, for rust.test.mjs. In its turn it asks once, or not at all when
// `quantity` is 0, and answers honestly. Then it asks six more times, 60 ms apart, with the handle that it kept.
import { Socket } from 'node:net'
import { setTimeout as delay } from 'node:timers/promises'
import { Worker } from '../../../sdk/js/client.mjs'

const host = await Worker.open(new Socket({ fd: 4 }))
process.once('disconnect', () => process.exit(0))
process.on('message', async ({ handle, resource, quantity }) => {
  const read = () => host.assignment(handle).storage(resource).read().catch(() => ({}))
  process.send({ matchesEast: quantity ? (await read()).region === 'east' : false })
  for (let more = 0; more < 6; more++) {
    await delay(60)
    await read()
  }
})
process.send({ ready: true })
