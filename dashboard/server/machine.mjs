import {execFile} from 'node:child_process'
import {createHash,createHmac,randomBytes} from 'node:crypto'
import {basename,isAbsolute} from 'node:path'
import {fileURLToPath} from 'node:url'
import {promisify} from 'node:util'
import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js'
import {dashboardURL,upstream} from './sources.mjs'

const script=fileURLToPath(new URL('./machine.py',import.meta.url))
const secret=randomBytes(32)
const literal=s=>typeof s==='string'&&!s.includes('\0')&&!s.includes('${')
const object=o=>o&&typeof o==='object'&&!Array.isArray(o)

// Only review metadata can cross the browser boundary. Re-derive the transport
// from the same file at confirmation, never from browser-provided arguments.
function inspect(owner,app,label,cfg){
  const id=createHash('sha256').update(JSON.stringify([app,label])).digest('hex')
  const version=createHmac('sha256',secret).update(JSON.stringify([owner,id,cfg])).digest('hex')
  const review={id,version,app,label,transport:'MCP'}
  const blocked=problem=>({review:{...review,problem}})
  if(!object(cfg)) return blocked('Invalid settings')
  if(cfg.enabled===false||cfg.disabled) return blocked('Disabled in '+app)
  if(cfg.enabled_tools||cfg.disabled_tools||cfg.tools||cfg.envFile||cfg.env_vars?.length)
    return blocked('Requires client-specific settings')
  if(cfg.url||cfg.httpUrl){
    review.transport='HTTP'
    if(cfg.command||cfg.type&&!['http','streamable-http'].includes(cfg.type))
      return blocked('Requires Streamable HTTP')
    if([cfg.headers,cfg.http_headers,cfg.env_http_headers,cfg.bearer_token_env_var,cfg.oauth,cfg.auth]
      .some(v=>v&&Object.keys(v).length)) return blocked('Requires client authentication')
    const endpoint=cfg.url||cfg.httpUrl
    if(!literal(endpoint)) return blocked('Requires variable substitution')
    let url
    try{url=dashboardURL(endpoint)}catch{return blocked('Requires a public HTTPS or 127.0.0.1 endpoint without credentials, query or fragment')}
    review.address=url.host
    return {review,transport:signal=>upstream(url.href,signal)}
  }
  review.transport='stdio'
  const {command,args=[],env={},cwd}=cfg
  if(cfg.type&&cfg.type!=='stdio'||!literal(command)||!command||
    !isAbsolute(command)&&!/^[\w.+-]+$/.test(command)) return blocked('Unsupported command')
  if(!Array.isArray(args)||!args.every(literal)||!object(env)||
    !Object.entries(env).every(([k,v])=>/^[A-Za-z_][A-Za-z0-9_]*$/.test(k)&&literal(v))||
    cwd!==undefined&&(!literal(cwd)||!isAbsolute(cwd))) return blocked('Requires client-specific settings')
  review.address=basename(command)
  return {review,transport:()=>new StdioClientTransport({command,args,env,cwd:cwd||process.env.HOME,stderr:'ignore',maxBufferSize:1024*1024})}
}

export async function machine(owner){
  const {stdout}=await promisify(execFile)('python3',['-I','-B',script],{timeout:5000,maxBuffer:8*1024*1024})
  const {entries,issues}=JSON.parse(stdout)
  const servers=entries.map(row=>inspect(owner,...row))
  return {servers:servers.map(s=>s.review),issues,
    select:(id,version)=>servers.find(s=>s.review.id===id&&s.review.version===version&&s.transport)}
}
