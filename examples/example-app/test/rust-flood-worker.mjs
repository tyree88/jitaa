// A worker that floods, for rust.test.mjs. In its turn it asks `quantity` times with no pause and answers by its
// first result. 200 ms later it asks again and again, with the handle that it kept, until its supervisor stops it.
import { Socket } from 'node:net'
import { setTimeout as delay } from 'node:timers/promises'
import { HostUnavailable, Worker } from '../runtime/client.mjs'

const host = await Worker.open(new Socket({ fd: 4 }))
process.once('disconnect', () => process.exit(0))
process.on('message', async ({ handle, resource, quantity }) => {
  const read = () => host.assignment(handle).storage(resource).read().catch(error => error)
  const first = await read()
  for (let more = 1; more < quantity; more++) await read()
  process.send({ matchesEast: first.region === 'east' })
  await delay(200)
  // A host that has gone answers nothing more.
  while (!(await read() instanceof HostUnavailable));
})
process.send({ ready: true })
