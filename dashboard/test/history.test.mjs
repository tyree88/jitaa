// The history: what it keeps, who can read it, and that a search is only a search.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {DatabaseSync} from 'node:sqlite'
import {history} from '../server/history.mjs'
import {feeds} from '../server/feeds.mjs'

const row=(at,operation,extra)=>({at,kind:'Gateway',actor:'Shop · process 1',operation,tool:'order_status',target:'Orders',...extra})

test('the history finds, pages and counts the rows of one workspace, and drops the oldest',()=>{
  const log=history(new DatabaseSync(':memory:'),300)
  for(let i=0;i<5;i++) log.add('a',row(1000+i,i===4?'Blocked':'Released',{call:'call-'+i}))
  log.add('b',row(1000,'Released'))
  log.add('a',row(1005,'Discovered'))
  log.add('a',{...row(1005,'Released'),kind:'Trace'}) // An exporter can claim anything.
  const ask=input=>log.search('a',{action:'history',...input})
  const first=ask({limit:2})
  assert.deepEqual([first.rows.map(r=>r.call),first.more,first.since],[['call-4','call-3'],true,1000])
  assert.deepEqual(ask({limit:3,before:first.rows[1].seq}).rows.map(r=>r.call),['call-2','call-1','call-0'])
  assert.deepEqual(ask({query:'SHOP blocked'}).rows.map(r=>r.call),['call-4'])
  // No sign of a search has a meaning for the database.
  for(const query of ['%',"' OR 1=1 --"]) assert.equal(ask({query}).rows.length,0)
  assert.equal(ask({group:'decision'}).rows.length,0)
  log.add('a',row(1005,'Requested',{call:'call-9'}))
  assert.deepEqual([{},{steps:true}].map(i=>ask({query:'call-9',...i}).rows.length),[0,1])
  assert.equal(ask({from:1002,until:1004}).rows.length,2)
  for(const input of [{limit:0},{group:'x'},{owner:'b'},{query:'x'.repeat(201)}]) assert.equal(ask(input),undefined)
  const count=log.count('a',{action:'activity',from:1000,until:1010,parts:2})
  assert.deepEqual(count.buckets.map(b=>[b.released,b.stopped]),[[4,1],[0,0]])
  assert.equal(log.count('a',{action:'activity',from:5,until:5,parts:2}),undefined)
  for(let i=0;i<600;i++) log.add('a',row(2000+i,'Released'))
  assert.ok(ask({}).since>2000)
  assert.equal(log.search('b',{action:'history'}).rows.length,1)
})

test('a change of the connections stays in the history with its owner, without a key, after the connection is gone',async()=>{
  const hub=feeds(':memory:','http://127.0.0.1:1')
  const send=(input,owner='a')=>hub.command(owner,input,(status,data)=>({status,...data}),undefined,undefined,{principal:'ada'})
  const {id,token}=await send({action:'add',config:{type:'app',name:'Shop',discover:[]}})
  const {token:next}=await send({action:'rotate',id})
  await send({action:'remove',id})
  const {rows}=await send({action:'history'})
  assert.deepEqual(rows.map(r=>[r.operation,r.actor,r.principal]),[['Connection removed','Shop','ada'],['Key replaced','Shop','ada'],['Connection added','Shop','ada']])
  assert.ok(![token,next].some(key=>JSON.stringify(rows).includes(key)))
  assert.deepEqual((await send({action:'history'},'b')).rows,[])
  assert.equal((await send({action:'history',limit:-1})).status,400)
  hub.close()
})
