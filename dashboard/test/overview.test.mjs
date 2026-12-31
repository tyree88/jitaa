// The access overview shows only what the host sent. What it does not know is not a zero.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {started,accessRows,board,fold,groups,says} from '../features/overview/overview.mjs'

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

test('the board keeps the order of the host and counts an agent once for each connection it can read',()=>{
  const held=(id,to,left)=>({...grant(id,left),source:to})
  const sources=[{id:'shop',type:'app',name:'Shop',state:'Ready'},{id:'orders',type:'mcp',name:'Orders',state:'Ready'},{id:'crm',type:'mcp',name:'CRM',state:'Ready'},
    run('first','Active',{grants:[held('g1','orders',200000),held('g2','orders',90000)]}),run('idle','Connected'),
    {...run('asks','Needs approval',{request:'r1',requestedTool:'read',requestedSource:'gone',connection:'Old',deadline:now+40000,grants:[held('g3','orders',5000)]}),app:undefined}]
  const decisions=['g1','g2','g3'].map((id,i)=>record(i+1,id,'approve'))
  const at=time=>board(accessRows({state:'Connected',events:[],sources,decisions},time),sources)
  const {runs,links}=at(now)
  assert.deepEqual(runs.map(r=>[r.id,r.reads.length]),[['first',2],['idle',0],['asks',2]])
  // The request is after the reads, and a connection that is gone still shows.
  assert.deepEqual(runs[2].reads.map(r=>r.status),['Allowed','Needs approval'])
  assert.deepEqual(links.map(l=>[l.name,l.readers]),[['Orders',2],['CRM',0],['Old',0]])
  assert.equal(at(now+6000).links[0].readers,1)
})

test('an ended read stays on the board with the calls stopped since, until the run asks for that tool again',()=>{
  const gate=(seq,operation,more)=>({seq,kind:'Gateway',execution:'x-one',operation,tool:'read',connection:'orders',received:now+seq,...more})
  const sources=[{id:'orders',type:'mcp',name:'Orders',state:'Ready'},run('one','Connected')]
  const events=[gate(6,'Blocked'),gate(5,'Blocked',{execution:'x-two'}),gate(4,'Blocked'),gate(3,'Assignment ended',{assignment:'g1',result:'cancelled'}),gate(2,'Blocked')]
  const over=(own,list=events)=>board(accessRows({state:'Connected',events:list,sources:[sources[0],own],decisions:[]},now),sources,list).runs[0].over
  assert.deepEqual(over(sources[1]).map(r=>[r.how,r.at,r.blocked.length]),[['Cut',now+3,2]])
  assert.equal(over(sources[1],[gate(3,'Assignment ended',{assignment:'g1',result:'expired'})])[0].how,'Time was up')
  assert.deepEqual(over(run('one','Needs approval',{request:'r1',requestedTool:'read',requestedSource:'orders',deadline:now+40000})),[])
})

test('many runs of one app share a row, with one entry for each tool and state and the end that comes first',()=>{
  const held=(id,left)=>({...grant(id,left),source:'orders',fields:['status']})
  const sources=[{id:'shop',type:'app',name:'Shop',state:'Ready'},{id:'orders',type:'mcp',name:'Orders',state:'Ready'},
    run('one','Active',{grants:[held('g1',200000)]}),run('two','Active',{grants:[held('g2',90000)]}),run('idle','Connected'),
    run('asks','Needs approval',{request:'r1',requestedTool:'read',requestedSource:'orders',connection:'Orders',deadline:now+40000}),
    {...run('own','Connected'),app:undefined}]
  const decisions=['g1','g2'].map((id,i)=>record(i+1,id,'approve'))
  const found=groups(board(accessRows({state:'Connected',events:[],sources,decisions},now),sources).runs)
  assert.deepEqual(found.map(g=>[g.name,g.runs.length]),[['Shop',4],['own',1]])
  assert.deepEqual(found[0].reads.map(r=>[r.status,r.reads.map(r=>r.source),r.deadline-now]),
    [['Allowed',['one','two'],90000],['Needs approval',['asks'],40000]])
})

test('an agent holds its processes by the user that each one names, and one without a user is not lost',()=>{
  const process=(id,about)=>({...run(id,'Active',{grants:[{...grant('g-'+id,60000),source:'orders',fields:['status']}]}),about})
  const sources=[{id:'shop',type:'app',name:'Shop',state:'Ready'},{id:'orders',type:'mcp',name:'Orders',state:'Ready'},
    process('one',{user:'ana',purpose:'Refund 1042'}),process('two',{user:'ben'}),process('three',{user:'ana',parent:'x',parentName:'one'}),process('four',{})]
  const decisions=['one','two','three','four'].map((id,i)=>record(i+1,'g-'+id,'approve'))
  const {runs,links}=board(accessRows({state:'Connected',events:[],sources,decisions},now),sources),[agent]=groups(runs)
  assert.deepEqual([agent.name,agent.runs.length,links[0].readers],['Shop',4,1])
  assert.deepEqual(agent.users.map(u=>[u.name,u.runs.map(r=>r.id),u.reads[0].reads.length]),
    [['ana',['one','three'],2],['ben',['two'],1],['No user named',['four'],1]])
  const ids=[agent,...agent.users].flatMap(g=>[g.id,...g.reads.map(r=>r.id)])
  assert.equal(new Set(ids).size,ids.length)
  assert.deepEqual(runs.map(r=>says(r.about)),['For ana · Refund 1042','For ben','For ana · Started by one',''])
})

test('the same event many times in a row is one line, and another event or owner starts a new one',()=>{
  const row=(seq,operation,extra)=>({seq,at:seq*1000,operation,tool:'read',...extra})
  const lines=fold([row(6,'Released'),row(5,'Released'),row(4,'Blocked'),row(3,'Released'),row(2,'Approved',{principal:'ada'}),row(1,'Approved',{principal:'ben'})])
  assert.deepEqual(lines.map(l=>[l.operation,l.n,l.since,l.at,l.first]),
    [['Released',2,5000,6000,5],['Blocked',1,4000,4000,4],['Released',1,3000,3000,3],['Approved',1,2000,2000,2],['Approved',1,1000,1000,1]])
})

test('an end of a process can take all that it started along',()=>{
  const run=(id,parent,closed)=>({id,about:{parent},gateway:{execution:id,closed}})
  const all=[run('a'),run('b','a'),run('c','b'),run('d'),run('e','a',true),run('x','y'),run('y','x')]
  assert.deepEqual(started(all,'a').map(s=>s.id),['b','c'])
  assert.deepEqual(started(all,'d'),[])
  assert.deepEqual(started(all,'x').map(s=>s.id),['y'])
})
