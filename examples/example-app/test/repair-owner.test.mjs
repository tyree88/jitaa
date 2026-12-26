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

import {playground} from '../runtime/api.mjs'
import {Readable} from 'node:stream'

test('withdrawing workspace permission while the apply body arrives prevents dispatch', async t => {
  const origin = 'http://127.0.0.1:3118'
  let allowed = true, cookie, dispatches = 0
  // Exercise the HTTP handler without starting a model or creating a pod.
  let run
  t.mock.method(PodRun.prototype,'begin',function(plan){
    run = this
    this.ownerRef = plan.ownerRef
    this.example = 'workloads'
    this.mode = plan.mode
    this.ids = ['b']
    this.workers = {b:{execution:'Running'}}
    this.child = {stdin:{write(){ dispatches++ }}}
    this.observe({alias:'b',kind:'bound',uid:'pod-one'})
    this.observe({alias:'b',kind:'requested',ticket:'current',tool:'metadata.write',
      ownerRef:plan.ownerRef,executionRef:'pod-one'})
  })
  t.mock.method(PodRun.prototype,'expire',async()=>{})
  const ops = playground(origin, undefined, '/ops', undefined, {selectModel:()=>({}),verifier:{
    authenticate:()=>({principal:'owner',workspace:'lab',workspaces:['lab']}),
    authorize:()=>allowed,
  }})
  t.after(()=>ops.close())
  async function post(path, body, duringRead=()=>{}) {
    const req = Readable.from((async function*(){
      duringRead()
      yield JSON.stringify(body)
    })())
    req.method = 'POST'
    req.url = '/ops/'+path
    req.headers = {host:new URL(origin).host,origin,'content-type':'application/json',cookie}
    let status
    await ops.handle(req,{
      setHeader(name,value){ if(name==='Set-Cookie') cookie=value[0].split(';')[0] },
      writeHead(code){ status=code }, end(){},
    })
    return status
  }
  assert.equal(await post('session',{key:'test',workspace:'lab'}),200)
  assert.equal(await post('workloads',{run:null,question:'Check fixture'}),200)
  assert.match(run.ownerRef,/^verified-[0-9a-f]{32}$/)
  const command = {run:run.id,action:'applyB',seq:run.events.length}
  assert.equal(await post('action',command,()=>{allowed=false}),403)
  assert.equal(dispatches,0)
})
