import { test } from 'node:test'
import assert from 'node:assert/strict'
import { investigation } from '../features/investigations/investigation.mjs'

const app = {kind:'Deployment',namespace:'test',name:'checkout',uid:'deploy-1'}
const other = {...app,uid:'deploy-2'}
const pod = {kind:'Pod',namespace:'test',name:'checkout-1',uid:'pod-1'}
function event(kind,alias,trace={},request) {
  return {kind,alias,trace,request,phase:'automatic',workers:{a:{permission:'Completed'},b:{permission:'Pending'}}}
}

test('joins a call to its UID and keeps same-name replacements separate',()=>{
  const items=[app,other]
  const events=[
    event('catalog','a',{items}), event('requested','a',{items,check:'replicas'}),
    event('granted','a'),event('opening','a',{target:app},'one'),
    event('lookup','a',{},'one'),event('released','a',{},'one'),
    event('scopeClosed','a'),event('sample','a',{target:app,answer:'0/1 ready'}),
    event('completed','a',{items:[app]}),event('exited','a'),
    event('catalog','b',{items:[pod],sources:{[pod.uid]:app}}),
    event('requested','b',{items:[pod],check:'containers'}),
  ]
  const model=investigation(events)
  assert.equal(model.discovered,3)
  assert.deepEqual(model.resources.get(app.uid).children.map(node=>node.item),[pod])
  assert.equal(model.resources.get(other.uid).children.length,0)
  assert.equal(model.resources.get(other.uid).findings.size,0)
  assert.deepEqual(model.activity[2].affected,items)
  assert.deepEqual(model.activity[5].affected,[app])
  assert.deepEqual(model.activity[9].affected,[])
  assert.equal(model.agents[1].state,'Needs approval')
})

test('a new permission never changes the previous stage on the same pod',()=>{
  const events=[
    event('catalog','b',{items:[pod],sources:{[pod.uid]:pod}}),
    event('requested','b',{items:[pod],check:'containers'}),event('granted','b'),
    event('released','b',{target:pod}),event('scopeClosed','b'),
    event('sample','b',{target:pod,answer:'0/1 ready'}),
    event('requested','b',{items:[pod],check:'events'}),event('declined','b'),
  ]
  const model=investigation(events)
  assert.equal(model.roots.length,1)
  assert.deepEqual(model.scopes.map(scope=>[scope.state,scope.releases]),[['Closed',1],['Denied',0]])
  assert.equal(model.roots[0].findings.get('b-containers').trace.answer,'0/1 ready')
  assert.equal(model.roots[0].findings.has('b-events'),false)
})

test('manual checks keep independent decisions and earlier evidence when a lookup loses to revocation',()=>{
  const events=[
    event('commissioned',undefined,{target:app}),event('catalog','a',{items:[app]}),
    event('catalog','b',{items:[app]}),event('requested','a',{target:app,check:'readiness'}),
    event('requested','b',{target:app,check:'rollout'}),event('granted','a'),event('granted','b'),
    event('opening','b',{target:app},'read'),event('revoking','b'),
  ]
  assert.equal(investigation(events.slice(0,1)).discovered,0)
  assert.equal(investigation(events).scopes[1].state,'Active')
  events.push(event('revoked','b'),event('blockedRelease','b',{},'read'),
    event('released','a',{},'next'),event('sample','a',{answer:'2 of 2 ready'},'next'))
  const model=investigation(events)
  assert.deepEqual(model.activity.at(-3).affected,[app])
  assert.equal(model.discovered,1)
  assert.deepEqual(model.scopes.map(scope=>[scope.state,scope.releases]),[['Active',1],['Revoked',0]])
  assert.equal(model.roots[0].findings.size,1)
})
