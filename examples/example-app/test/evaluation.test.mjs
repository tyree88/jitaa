import {test} from 'node:test'
import assert from 'node:assert/strict'
import {evaluation,evaluationReport} from '../runtime/evaluation.mjs'

test('evaluation links the release contract and every Rust migration issue once',async()=>{
  const {requirements,coverage,stages,prompt}=await evaluation(null)
  assert.deepEqual(requirements.map(row=>row.id),['RQ1','RQ2','RQ3','RQ4','RQ5','RQ6'])
  assert.equal(Object.values(coverage).reduce((a,b)=>a+b),47)
  const ids=stages.flatMap(({first,last})=>Array.from({length:last-first+1},(_,i)=>first+i))
  assert.deepEqual(ids,Array.from({length:28},(_,i)=>116+i))
  assert.match(prompt,/Never approve #125 yourself/)
})

test('the browser can distinguish failed checks from a missing report and never receives raw logs',async()=>{
  const {report}=await evaluation(null)
  assert.equal(report,null)
  const failed={revision:'0'.repeat(40),dirty:true,at:new Date().toISOString(),
    checks:{core:null,rust:null,binding:null,gateway:null,comparison:null,browser:null}}
  assert.deepEqual(evaluationReport.parse(failed),failed)
  assert.equal(evaluationReport.safeParse({...failed,logs:'private'}).success,false)
  assert.equal(evaluationReport.safeParse({...failed,checks:{...failed.checks,browser:[]}}).success,false)
})
