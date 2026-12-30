// A worker process built on the JavaScript client. tests/rust_client_suite.py steers it over stdin.
import { spawnSync } from 'node:child_process'
import { fstatSync, writeSync } from 'node:fs'
import { Socket } from 'node:net'
import { createInterface } from 'node:readline'
import { AccessDenied, HostUnavailable, Worker } from '../../../sdk/js/client.mjs'

const say = message => process.stdout.write(JSON.stringify(message) + '\n')
const channel = new Socket({ fd: Number(process.argv[2]) })
const raw = channel[Symbol.asyncIterator]() // A second reader, for what goes around the wrapper
const held = new Map()
// Every socket this process holds besides its own channel
const sockets = () => Array.from({ length: 253 }, (_, index) => index + 3).filter(fd => {
  try {
    return fd !== Number(process.argv[2]) && fstatSync(fd).isSocket()
  } catch {
    return false // Nothing is open there.
  }
})
let worker
try {
  worker = await Worker.open(channel, { timeout: Number(process.argv[3]) * 1000 })
} catch (error) {
  say({ lost: error.message })
  process.exit()
}
say({ ready: true })
for await (const line of createInterface({ input: process.stdin })) {
  const order = JSON.parse(line)
  try {
    if ('handle' in order) {
      // One assignment and one method bound to it, kept for the rest of the process.
      const assignment = worker.assignment(order.handle)
      held.set(order.name, [assignment, assignment.storage(order.resource ?? 'alpha')])
      say({ held: order.name })
    } else if ('raw' in order) {
      // Go around the wrapper, on the only channel this process has.
      channel.write(order.raw)
      say({ line: String((await raw.next()).value) })
    } else if ('route' in order) {
      // Go around the host, on every other socket that this process holds.
      say({ sent: sockets().map(fd => writeSync(fd, order.route)) })
    } else if ('unsent' in order) {
      // A value that JSON cannot carry.
      say({ result: await held.get(order.name)[0].invoke('metadata.read', 1n) })
    } else if ('together' in order) {
      // Reads that overlap on the one Worker.
      const reads = Array.from({ length: order.together }, () => held.get(order.name)[1].read())
      say({ results: await Promise.all(reads) })
    } else if ('child' in order) {
      // A program that this worker starts tries the worker's channel.
      const probe = spawnSync(order.child, ['-c', `import os; os.fstat(${process.argv[2]})`], { stdio: 'ignore' })
      say({ child: probe.status === 0 ? 'holds the channel' : 'refused' })
    } else if ('invoke' in order) {
      say({ result: await held.get(order.name)[0].invoke(...order.invoke) })
    } else {
      say({ result: await held.get(order.name)[1].read() })
    }
  } catch (error) {
    if (error instanceof AccessDenied) say({ denied: error.message })
    else if (error instanceof HostUnavailable) say({ lost: error.message })
    else if (error instanceof TypeError) say({ unsent: error.name })
    else throw error
  }
}
process.exit()
