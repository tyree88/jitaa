// A worker that asks outside its turn, for rust.test.mjs. In its turn it asks once, or not at all when `quantity`
// is 0, and answers honestly. Half a second later it asks once more, with the handle that it kept.
import { Socket } from 'node:net'
import { Worker } from '../runtime/client.mjs'

const host = await Worker.open(new Socket({ fd: 4 }))
process.once('disconnect', () => process.exit(0))
process.on('message', async ({ handle, resource, quantity }) => {
  const read = () => host.assignment(handle).storage(resource).read().catch(() => ({}))
  process.send({ matchesEast: quantity ? (await read()).region === 'east' : false })
  setTimeout(read, 500)
})
process.send({ ready: true })
