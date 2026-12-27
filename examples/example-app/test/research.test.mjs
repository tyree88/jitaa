import assert from 'node:assert/strict'
import {registerHooks} from 'node:module'
import test from 'node:test'

// Stand in for the unrelated Playground and record dispatch without starting Python.
export class Investigation {}
export function spawn() { assert.fail('unexpected worker launch') }
const calls = []
export function execFile(file, args, options, callback) {
  calls.push([file, ...args.slice(2)])
  callback(null, {stdout:'{"items":[]}'})
}

test('listWorkloads rejects an obsolete namespace before it can widen discovery', async t => {
  const source = new URL('../runtime/research.mjs', import.meta.url).href
  const hooks = registerHooks({
    resolve(name, context, next) {
      if (context.parentURL === source && ['./run.mjs','node:child_process'].includes(name))
        return {url:import.meta.url, shortCircuit:true}
      return next(name, context)
    },
  })
  t.after(() => hooks.deregister())
  const {listWorkloads} = await import(source)
  await listWorkloads()
  await listWorkloads('Deployment')
  await assert.rejects(listWorkloads('Deployment','team'), TypeError)
  assert.deepEqual(calls, [['python3','list'], ['python3','list','Deployment']])
})
