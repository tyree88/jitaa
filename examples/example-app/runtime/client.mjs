// A worker's client for the Rust host, the JavaScript twin of ephemeral_agents.host. It asks for protected
// reads. The host decides and releases. It caches no decision and never retries.

const VERSION = 1
const LIMIT = 64 * 1024 // Bytes in one reply. The host's provider cannot send it more.
// The host writes exactly these two fields. Matching both at once leaves no room for a third or a repeated one.
const REPLY = /^\{\s*"serial"\s*:\s*(\d+|null)\s*,\s*"(result|error)"\s*:(.*)\}\s*$/s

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

  static async open(channel, { timeout = 15_000 } = {}) {
    const worker = new Worker()
    worker.#channel = channel
    worker.#chunks = channel[Symbol.asyncIterator]()
    worker.#timeout = timeout
    channel.on('error', () => {}) // The read that follows reports it.
    await worker.#orEnd(async () => {
      const reply = JSON.parse(await worker.#exchange({ versions: [VERSION] }))
      if (reply?.version !== VERSION || Object.keys(reply).length !== 1) throw new Error('No common version')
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

  #invoke(handle, action, resource) {
    // One request at a time. The host ends a channel that sends a second one before its answer.
    const answer = this.#last.then(() => this.#orEnd(async () => {
      const serial = ++this.#serial
      const line = await this.#exchange({ serial, handle, action, resource })
      const [, answered, kind, text] = REPLY.exec(line) ?? []
      const value = JSON.parse(text)
      // The host may refuse a request without having read its serial. A result always names it.
      if (kind === 'error' && value === 'Access denied' && [String(serial), 'null'].includes(answered)) return null
      if (kind !== 'result' || answered !== String(serial) || value === null || typeof value !== 'object' ||
          Array.isArray(value)) throw new Error('Unexpected answer')
      return value
    }))
    this.#last = answer.catch(() => {})
    return answer.then(value => {
      if (value === null) throw new AccessDenied()
      return value
    })
  }

  async #exchange(message) {
    const timer = setTimeout(() => this.close(), this.#timeout)
    try {
      this.#channel.write(JSON.stringify(message) + '\n')
      let line = Buffer.alloc(0)
      while (!line.includes('\n')) {
        const { value, done } = await this.#chunks.next()
        if (done || line.length + value.length > LIMIT) throw new Error('No whole answer')
        line = Buffer.concat([line, value])
      }
      if (line.indexOf('\n') !== line.length - 1) throw new Error('More than one answer')
      return new TextDecoder('utf-8', { fatal: true }).decode(line)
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
