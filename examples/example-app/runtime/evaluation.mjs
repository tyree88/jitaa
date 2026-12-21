import {readFile} from 'node:fs/promises'
import {z} from 'zod'
import {register} from './principles.mjs'

const root=new URL('../../../',import.meta.url)
const count=z.number().int().positive()
const state=z.enum(['open','closed'])
// Host-wide, synthetic evaluation only. Never serve test logs or raw issue data.
export const evaluationReport=z.strictObject({
  revision:z.string().regex(/^[a-f0-9]{40}$/),dirty:z.boolean(),at:z.iso.datetime({offset:true}),
  checks:z.strictObject({
    core:count.nullable(),rust:count.nullable(),binding:count.nullable(),gateway:count.nullable(),
    browser:z.array(z.strictObject({calls:z.number().int().nonnegative(),received:z.boolean()})).length(7).nullable(),
    comparison:z.array(z.strictObject({
      workers:count,metric:z.enum(['Read p95','Cancel p99','Attempts/s','Peak RSS']),
      ratio:z.number().nonnegative(),outcome:z.enum(['pass','miss','inconclusive']),
    })).length(12).nullable(),
    issues:z.strictObject({total:count,open:z.number().int().nonnegative(),rust:state,rustIssues:z.array(state).length(28).optional(),
      operations:z.array(state).length(15)}).nullish(),
  }),
})

export async function evaluation(file=new URL('.scratch/operations/evaluation.json',root)){
  const spec=await readFile(new URL('PRD.md',root),'utf8')
  const requirements=[...spec.matchAll(/^\| (RQ\d+) \| ([^|]+) \| ([^|]+) \|/gm)]
    .map(([,id,goal,tests])=>({id,goal,tests}))
  const migration=await readFile(new URL('docs/rust-migration.md',root),'utf8')
  const stages=[...migration.matchAll(/^\| (M\d+ · [^|]+) \| (\d+)–(\d+) \| ([^|]+) \|$/gm)]
    .map(([,name,first,last,exit])=>({name,first:Number(first),last:Number(last),exit}))
  const prompt=migration.match(/## Agent prompt\s+```text\n([\s\S]+?)\n```/)?.[1]
  if(!prompt || stages.length!==10 || requirements.length!==6) throw Error('Incomplete spec')
  const coverage={Implemented:0,Partial:0,Proposed:0}
  for(const principle of register()) coverage[principle.computed]++
  let report=null
  try{
    if(file) report=evaluationReport.parse(JSON.parse(await readFile(file,'utf8')))
  }catch(error){
    if(error.code!=='ENOENT') throw error
  }
  return {requirements,coverage,stages,prompt,report}
}
