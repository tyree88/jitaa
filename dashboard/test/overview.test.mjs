// The access overview shows only what the host sent. What it does not know is not a zero.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {accessRows} from '../features/overview/overview.mjs'

const now=Date.UTC(2030,0,1,12)
const run=(id,state,gateway)=>({id,name:id,type:'gateway',app:'shop',state,gateway:{execution:'x-'+id,calls:0,closed:false,grants:[],...gateway}})
const grant=(assignment,left)=>({assignment,tool:'read',connection:'Orders',reads:20,deadline:now+left})
const record=(seq,assignment,operation,call)=>({seq,assignment,operation,decision:'allow',...(call&&{call})})

test('what waits for the owner comes first, then what ends soonest, and an ended run is not there',()=>{
  const feeds={state:'Connected',events:[],
    sources:[{id:'shop',type:'app',name:'Shop',state:'Ready'},run('idle','Connected'),run('late','Active',{grants:[grant('g1',200000)]}),
      run('soon','Active',{grants:[grant('g2',1000)]}),run('over','Ended',{closed:true}),
      run('asks','Needs approval',{request:'r1',requestedTool:'read',connection:'Orders',deadline:now+40000,grants:[grant('g3',5000)]})],
    decisions:[record(5,'g1','invoke','c1'),record(4,'g1','approve'),record(3,'g2','approve'),record(2,'g3','revoked'),record(1,'g3','approve')]}
  const rows=accessRows(feeds,now)
  assert.deepEqual(rows.map(r=>[r.name,r.status,r.used]),[['asks','Needs approval',undefined],['soon','Allowed',0],['asks','Not allowed',0],
    ['late','Allowed',1],['idle','No access',undefined]])
  assert.equal(rows[0].app,'Shop')
  // The time runs out without a message from the host.
  assert.equal(accessRows(feeds,now+2000).find(r=>r.name==='soon').status,'Not allowed')
  assert.ok(accessRows({...feeds,state:'Disconnected'},now).every(r=>r.status==='Not known'))
})
