// The real server as somebody deploys it: behind a public name, with owners that sign in.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {execFileSync,spawn,spawnSync} from 'node:child_process'
import {mkdtempSync,readFileSync,rmSync,statSync,writeFileSync} from 'node:fs'
import {request} from 'node:http'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {deployment} from '../server/deployment.mjs'
import {dashboardURL} from '../server/sources.mjs'
import {until} from './until.mjs'

const cwd=fileURLToPath(new URL('..',import.meta.url))
const folder=mkdtempSync(join(tmpdir(),'ea-deploy-'))
const owners=join(folder,'owners.json')
const env={PATH:process.env.PATH,HOME:folder,EA_PUBLIC_URL:'https://jitaa.example.com',EA_OWNER_KEYS:owners,EA_DATA_DIR:join(folder,'data')}
test.after(()=>rmSync(folder,{recursive:true}))
const owner=(...args)=>execFileSync(process.execPath,['owner-key.mjs',...args],{cwd,env,encoding:'utf8',stdio:'pipe'}).trim()

test('a deployed dashboard does not start without an owner and a safe address',()=>{
  assert.equal(deployment({}),undefined)
  assert.throws(()=>deployment({EA_LISTEN:'0.0.0.0'}),/EA_PUBLIC_URL/)
  assert.throws(()=>deployment(env),/No owner can sign in/)
  assert.throws(()=>deployment({...env,EA_OWNER_KEYS:''}),/EA_OWNER_KEYS/)
  for(const EA_PUBLIC_URL of ['http://jitaa.example.com','https://jitaa.example.com/path','jitaa']) assert.throws(()=>deployment({...env,EA_PUBLIC_URL}),/https/)
})

test('the dashboard does not start on Rust without the engine',()=>{
  // A python3 that has no extension, also where the suite runs on one that has it. Then one that was killed, which has no status.
  for(const end of ['exit 1','kill -9 $$']){
    writeFileSync(join(folder,'python3'),'#!/bin/sh\n'+end+'\n',{mode:0o755})
    const {status,stderr}=spawnSync(process.execPath,['server.mjs'],{cwd,encoding:'utf8',timeout:20000,
      env:{HOME:folder,PATH:folder+':'+env.PATH,PORT:'3162',EPHEMERAL_ENGINE:'rust'}})
    assert.equal(status,1,end)
    assert.match(stderr,/needs the package jitaa-rust/)
  }
})

test('only hosts that the operator names can be on a private network',t=>{
  t.after(()=>delete process.env.EA_PRIVATE_HOSTS)
  for(const url of ['http://orders:8000/mcp','https://10.0.0.5/mcp']) assert.throws(()=>dashboardURL(url))
  process.env.EA_PRIVATE_HOSTS='orders:8000, 10.0.0.5'
  for(const url of ['http://orders:8000/mcp','https://10.0.0.5/mcp']) assert.equal(dashboardURL(url).href,url)
  for(const url of ['http://orders:9000/mcp','http://crm:8000/mcp','https://10.0.0.6/mcp']) assert.throws(()=>dashboardURL(url))
})

test('the Python client sends a key over HTTPS, or to this machine only',()=>{
  const code=`
import sys
from jitaa_client import Agent
for url in sys.argv[1:]:
    try:
        Agent(url, "ea_app_" + "0" * 64)
        print("yes")
    except ValueError:
        print("no")
`
  const urls=['https://jitaa.example.com/ops/mcp','https://jitaa.example.com:8443/ops/mcp','http://127.0.0.1:3100/ops/mcp','http://localhost:3100/ops/mcp',
    'http://jitaa.example.com/ops/mcp','http://10.0.0.5:3100/ops/mcp','https://u:p@jitaa.example.com/ops/mcp','https://jitaa.example.com/other']
  const answers=execFileSync('python3',['-B','-c',code,...urls],{encoding:'utf8',env:{PATH:env.PATH,PYTHONPATH:fileURLToPath(new URL('../../sdk/python',import.meta.url))}})
  assert.deepEqual(answers.trim().split('\n'),['yes','yes','yes','yes','no','no','no','no'])
})

test('owners sign in through the public name, and nothing else is open',async t=>{
  const key=owner('ada')
  assert.match(key,/^[0-9a-f]{64}$/)
  assert.ok(!readFileSync(owners,'utf8').includes(key))
  assert.equal(statSync(owners).mode&0o777,0o600)
  assert.notEqual(owner('grace'),key)
  assert.notEqual(spawnSync(process.execPath,['owner-key.mjs'],{cwd,env}).status,0)

  const port=3161
  const server=spawn(process.execPath,['server.mjs'],{cwd,env:{...env,PORT:String(port)},stdio:['ignore','ignore','inherit']})
  t.after(()=>server.kill())
  const call=(path,{host='jitaa.example.com',method='GET',body,...headers}={})=>new Promise((resolve,reject)=>{
    const req=request({port,host:'127.0.0.1',path,method,headers:{Host:host,...(body&&{'Content-Type':'application/json'}),...headers}},res=>{
      let text=''
      res.on('data',part=>text+=part).on('end',()=>resolve({status:res.statusCode,headers:res.headers,text}))
    }).on('error',reject)
    req.end(body&&JSON.stringify(body))
  })
  await until('start',()=>call('/healthz').then(r=>r.status===200,()=>false))

  for(const path of ['/playground','/playground/monitor','/principles','/recovery','/play/session','/.well-known/agent-card.json','/ops/a2a'])
    assert.equal((await call(path)).status,404,path)
  const origin='https://jitaa.example.com'
  const post=(path,body,more)=>call(path,{method:'POST',body,Origin:origin,...more})
  assert.equal((await post('/ops/session',{},{host:'127.0.0.1:'+port})).status,403)
  assert.equal((await post('/ops/session',{},{Origin:'https://evil.example'})).status,403)
  assert.equal((await post('/ops/session',{})).status,401)
  assert.equal((await post('/ops/feeds',{action:'sample'})).status,401)
  const login=await post('/ops/session',{key})
  assert.equal(login.status,200,login.text)
  assert.equal(JSON.parse(login.text).deployed,true)
  const [cookie]=login.headers['set-cookie']
  assert.match(cookie,/; HttpOnly; SameSite=Strict; Secure/)
  const feeds=body=>post('/ops/feeds',body,{Cookie:cookie.split(';')[0]})
  for(const action of ['models','machine','connect','contexts']) assert.equal((await feeds({action})).status,400,action)
  // The server's own loopback services are not tools, but the sample works without the public address.
  assert.equal((await feeds({action:'add',config:{type:'mcp',name:'Inside',url:'http://127.0.0.1:9/mcp'}})).status,400)
  assert.equal((await feeds({action:'add',config:{type:'aws',name:'Account',profile:'default',region:'us-east-1'}})).status,400)
  assert.equal((await feeds({action:'sample'})).status,201)
  assert.equal((await post('/ops/workloads',{},{Cookie:cookie.split(';')[0]})).status,404)
  assert.equal((await call('/ops/mcp',{method:'POST'})).status,401)
})
