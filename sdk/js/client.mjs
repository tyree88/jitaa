// Copyright 2026 Tyree Pearson
// SPDX-License-Identifier: Apache-2.0

// A worker's client for the Rust host, the JavaScript twin of ephemeral_agents.host. It asks for protected
// reads. The host decides and releases. It caches no decision and never retries.

const VERSION = 1
const LIMIT = 64 * 1024 // Bytes in one reply. The host's provider cannot send it more.

// One frame as JSON and nothing looser. JSON.parse keeps the last of two equal names, reads 1e400 as Infinity
// and reads 1.0 as the integer 1. An integer above 2^53 stays as JavaScript reads it: the nearest number.
function decode(text) {
  let fields = -1 // The reviver also visits the whole value, under an empty name.
  const fractions = [] // Where a number is written with a fraction or an exponent
  const frame = JSON.parse(text, function (name, value, { source }) {
    if (typeof value === 'number') {
      if (!Number.isFinite(value)) throw new Error('No finite number')
      if (!/^-?\d+$/.test(source)) fractions.push([this, name])
    }
    fields += !Array.isArray(this)
    return value
  })
  // A repeated name, at any depth, leaves more names in the text than fields in the value.
  const names = [...text.matchAll(/"(?:[^"\\]|\\.)*"(\s*:)?/g)].filter(match => match[1]).length
  if (names !== fields) throw new Error('Repeated name')
  // The serial and the version are integers. 1.0 equals 1 and is none.
  if (fractions.some(([holder, name]) => holder === frame && ['serial', 'version'].includes(name))) {
    throw new Error('No integer')
  }
  return frame
}

export class AccessDenied extends Error {
  constructor() { super('Access denied') }
}

export class HostUnavailable extends Error {
  constructor() { super('Host unavailable') }
}

// One worker on the socket its supervisor passed down. The socket is the worker's identity.
export class Worker {
  #channel
  #chunks
  #timeout
  #serial = 0
  #last = Promise.resolve()
  #rest = Buffer.alloc(0) // What came after the newline of the last reply

  static async open(channel, { timeout = 15_000 } = {}) {
    const worker = new Worker()
    worker.#channel = channel
    worker.#chunks = channel[Symbol.asyncIterator]()
    worker.#timeout = timeout
    channel.on('error', () => {}) // The read that follows reports it.
    await worker.#orEnd(async () => {
      const reply = await worker.#exchange({ versions: [VERSION] })
      if (reply.version !== VERSION || Object.keys(reply).length !== 1) throw new Error('No common version')
    })
    return worker
  }

  assignment(handle) {
    const invoke = (action, resource) => this.#invoke(handle, action, resource)
    return {
      // Ask the host for one protected call.
      invoke,
      // One resource of this assignment. A new approval needs a new object.
      storage: resource => ({ read: () => invoke('metadata.read', resource) }),
    }
  }

  close() { this.#channel.destroy() }

  async #invoke(handle, action, resource) {
    // A value that JSON cannot carry is the caller's error. It is thrown here, before the channel is touched.
    JSON.stringify([handle, action, resource])
    // One request at a time. The host ends a channel that sends a second one before its answer.
    const answer = this.#last.then(() => this.#orEnd(async () => {
      const serial = ++this.#serial
      const { serial: answered = null, ...reply } = await this.#exchange({ serial, handle, action, resource })
      const names = Object.keys(reply).join()
      // The host may refuse a request without having read its serial. A result always names it.
      if (names === 'error' && reply.error === 'Access denied' && [serial, null].includes(answered)) return null
      const { result } = reply
      if (names !== 'result' || answered !== serial || result === null || typeof result !== 'object' ||
          Array.isArray(result)) throw new Error('Unexpected answer')
      return result
    }))
    this.#last = answer.catch(() => {})
    const result = await answer
    if (result === null) throw new AccessDenied()
    return result
  }

  async #exchange(message) {
    const timer = setTimeout(() => this.close(), this.#timeout)
    try {
      this.#channel.write(JSON.stringify(message) + '\n')
      let line = this.#rest
      while (!line.includes('\n')) {
        const { value, done } = await this.#chunks.next()
        if (done || line.length + value.length > LIMIT) throw new Error('No whole answer')
        line = Buffer.concat([line, value])
      }
      // A reply ends at its newline. What follows is the next reply.
      const end = line.indexOf('\n') + 1
      this.#rest = line.subarray(end)
      // UTF-8 and nothing else: a byte that is not UTF-8 throws, and a byte order mark stays, where it is no JSON.
      return decode(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(line.subarray(0, end)))
    } finally {
      clearTimeout(timer)
    }
  }

  // End the channel on anything but a clear answer. A late one must never be read as the next.
  async #orEnd(step) {
    try {
      return await step()
    } catch {
      this.close()
      throw new HostUnavailable()
    }
  }
}
