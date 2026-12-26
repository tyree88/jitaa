import test from 'node:test'
import assert from 'node:assert/strict'
import {PodRun} from '../runtime/research.mjs'

test('only the commissioning owner can approve the pending repair on the bound execution', () => {
  const run = new PodRun()
  const sent = []
  run.ids = ['b']
  run.workers = {b:{execution:'Running'}}
  run.example = 'workloads'
  run.mode = 'diagnose'
  run.ownerRef = 'owner-one'
  run.child = {stdin:{write:line=>sent.push(JSON.parse(line))}}
  run.observe({alias:'b',kind:'bound',uid:'pod-one'})
  run.observe({alias:'b',kind:'requested',ticket:'first',tool:'metadata.write',ownerRef:'owner-one',executionRef:'pod-one'})
  const seq = run.events.length
  assert.equal(run.act('approveB',seq,'owner-one'),false)
  assert.equal(run.act('applyB',seq,'owner-two'),false)
  assert.equal(run.act('applyB',seq),false)
  run.observe({alias:'b',kind:'bound',uid:'pod-two'})
  assert.equal(run.act('applyB',seq,'owner-one'),false)
  assert.deepEqual(sent,[])
  run.observe({alias:'b',kind:'requested',ticket:'second',tool:'metadata.write',ownerRef:'owner-one',executionRef:'pod-two'})
  assert.equal(run.act('applyB',seq,'owner-one'),false)
  assert.equal(run.act('applyB',run.events.length,'owner-one'),true)
  assert.equal(run.act('applyB',run.events.length,'owner-one'),false)
  assert.deepEqual(sent,[['apply','b','second']])
})

test('a repair request must name the same session, pod and a real ticket', () => {
  for (const override of [{ownerRef:'other'},{executionRef:'other'},{ticket:undefined}]) {
    const run = new PodRun()
    run.ids = ['b']
    run.workers = {b:{execution:'Running'}}
    run.example = 'workloads'
    run.mode = 'diagnose'
    run.ownerRef = 'owner-one'
    run.child = {stdin:{write:()=>assert.fail('unexpected supervisor command')}}
    run.observe({alias:'b',kind:'bound',uid:'pod-one'})
    run.observe({alias:'b',kind:'requested',ticket:'current',tool:'metadata.write',
      ownerRef:'owner-one',executionRef:'pod-one',...override})
    assert.equal(run.act('applyB',run.events.length,'owner-one'),false)
  }
})
