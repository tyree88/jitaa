// What the host itself did for one workspace: decisions of the owner, runs of the agents, their calls and changes of the
// connections. It stays when a run or a connection is gone. It is for reading only: no access follows from it.
import {z} from 'zod'

const groups={
  decision:['Waiting for approval','Approved','Approval refused','Denied','Ending assignment','Assignment ended','End unconfirmed','Delegation allowed','Delegated grant',
    'Request expired','Request ended','Revoked','Can ask again','Approved for every process','Stopped for every process'],
  call:['Released','Withheld','Blocked','Failed'],
  agent:['Registered','Connected','Ended','Expired','Unavailable','Task incomplete'],
  connection:['Connection added','Connection removed','Key replaced'],
  // What came before the outcome of a call. A search leaves it out unless it asks for it.
  step:['Requested','Invoked'],
}
const group=new Map(Object.entries(groups).flatMap(([name,operations])=>operations.map(o=>[o,name])))
const time=z.int().min(0)
const search=z.strictObject({action:z.literal('history'),query:z.string().max(200).default(''),group:z.enum(Object.keys(groups)).optional(),
  steps:z.boolean().default(false),from:time.optional(),until:time.optional(),before:time.optional(),limit:z.int().min(1).max(1000).default(100)})
const counts=z.strictObject({action:z.literal('activity'),from:time,until:time,parts:z.int().min(1).max(200)})
  .refine(({from,until})=>until>from)

export function history(db,keep=100000){
  db.exec(`CREATE TABLE IF NOT EXISTS history(seq INTEGER PRIMARY KEY, owner TEXT, at INTEGER, grp TEXT, operation TEXT, text TEXT, row TEXT);
    CREATE INDEX IF NOT EXISTS history_owner ON history(owner,seq);
    CREATE INDEX IF NOT EXISTS history_time ON history(owner,at,operation)`)
  const insert=db.prepare('INSERT INTO history(owner,at,grp,operation,text,row) VALUES(?,?,?,?,?,?)')
  const trim=db.prepare('DELETE FROM history WHERE owner=? AND seq<=(SELECT seq FROM history WHERE owner=? ORDER BY seq DESC LIMIT 1 OFFSET ?)')
  const oldest=db.prepare('SELECT min(at) AS at FROM history WHERE owner=?')
  let added=0
  return {
    // A report of an exporter is not here, because the host cannot vouch for it.
    add(owner,row){
      const grp=group.get(row.operation)
      if(!grp||!['Gateway','Owner'].includes(row.kind)) return
      const {seq,source,received,...kept}=row
      const text=[row.actor,row.operation,row.tool,row.target,row.principal,row.result,row.provider,row.user,row.purpose,row.client,row.parent,row.parentName,row.execution,row.call].filter(Boolean).join(' ').toLowerCase()
      insert.run(owner,row.at,grp,row.operation,text,JSON.stringify(kept))
      if(++added%256===0) trim.run(owner,owner,keep)
    },
    // One page, newest first. `before` is the last number of the page above.
    search(owner,input){
      const {success,data}=search.safeParse(input)
      if(!success) return
      const {query,from,until,before,limit}=data
      const where=['owner=?'],values=[owner]
      const add=(sql,...value)=>{where.push(sql);values.push(...value)}
      if(data.group) add('grp=?',data.group)
      else if(!data.steps) add("grp<>'step'")
      if(before!==undefined) add('seq<?',before)
      if(from!==undefined) add('at>=?',from)
      if(until!==undefined) add('at<?',until)
      // shortcut: reads every row of the workspace, a full-text index when 100,000 rows are too slow
      for(const word of query.toLowerCase().split(/\s+/).filter(Boolean)) add('instr(text,?)>0',word)
      const rows=db.prepare('SELECT seq,grp,row FROM history WHERE '+where.join(' AND ')+' ORDER BY seq DESC LIMIT ?').all(...values,limit+1)
      return {rows:rows.slice(0,limit).map(({seq,grp,row})=>({...JSON.parse(row),seq,group:grp})),more:rows.length>limit,since:oldest.get(owner).at}
    },
    // How many calls ended in which way, in equal parts of a time.
    count(owner,input){
      const {success,data}=counts.safeParse(input)
      if(!success) return
      const {from,until,parts}=data,size=(until-from)/parts
      const buckets=Array.from({length:parts},(_,i)=>({at:from+i*size,until:from+(i+1)*size,released:0,stopped:0}))
      for(const {part,operation,n} of db.prepare(`SELECT CAST((at-?)/? AS INTEGER) AS part,operation,count(*) AS n FROM history
        WHERE owner=? AND at>=? AND at<? AND operation IN('Released','Withheld','Blocked','Failed') GROUP BY part,operation`).all(from,size,owner,from,until))
        if(buckets[part]) buckets[part][operation==='Released'?'released':'stopped']+=n
      return {buckets,since:oldest.get(owner).at}
    },
  }
}
