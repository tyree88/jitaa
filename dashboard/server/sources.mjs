import {createHash} from 'node:crypto'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js'
import { BedrockAgentCoreControlClient, ListAgentRuntimesCommand } from '@aws-sdk/client-bedrock-agentcore-control'
import { fromIni } from '@aws-sdk/credential-provider-ini'

import {Agent} from 'undici'
import {lookup} from 'node:dns'
import {isIP} from 'node:net'
import ipaddr from 'ipaddr.js'

// The hosts on a private network that the operator of the dashboard allows as tools: EA_PRIVATE_HOSTS=orders:8000,crm.internal
const allowed=url=>(process.env.EA_PRIVATE_HOSTS??'').split(',').some(host=>host.trim()&&host.trim().toLowerCase()===url.host)
// Loopback and those hosts are reached directly.
const direct=url=>url.hostname==='127.0.0.1'||allowed(url)
// On a deployed dashboard the loopback address is the server, and an owner has no more right to its other services.
export const exposed=value=>new URL(value).hostname!=='127.0.0.1'||allowed(new URL(value))

// Only dashboard-configured public HTTPS endpoints need the restricted
// dispatcher. Pin the resolved address at connect time and never follow links.
function publicAddress(address) {
  return ipaddr.process(address).range()==='unicast'
}
const internet=new Agent({connect:{
  lookup(host,options,callback) {
    lookup(host,{...options,all:true},(error,rows)=>{
      if(error || !rows.length || rows.some(row=>!publicAddress(row.address))) return callback(Error('Unavailable'))
      if(options.all) callback(null,rows)
      else callback(null,rows[0].address,rows[0].family)
    })
  },
},maxResponseSize:1024*1024})

export function dashboardURL(value) {
  const url=endpoint(value)
  const host=url.hostname.replace(/^\[|\]$/g,'')
  if(!direct(url) && isIP(host) && !publicAddress(host)) throw Error()
  return url
}

export async function directory(config,signal) {
  const deadline=AbortSignal.any([signal,AbortSignal.timeout(12000)])
  if(config.type==='aws') return readSource('agentcore',{
    EA_AGENTCORE_PROFILE:config.profile,EA_AGENTCORE_REGION:config.region,
  },deadline)
  const url=dashboardURL(config.url)
  const dispatcher=direct(url)?undefined:internet
  return config.type==='a2a'?agentCard(url,deadline,dispatcher):mcpTools(url,deadline,dispatcher,config.token)
}

export function configured(env=process.env) {
  return {
    a2a:Boolean(env.EA_A2A_CARD_URL),
    mcp:Boolean(env.EA_MCP_URL),
    agentcore:Boolean(env.EA_AGENTCORE_PROFILE && env.EA_AGENTCORE_REGION),
  }
}

function endpoint(value) {
  const url=new URL(value)
  if (url.username || url.password || url.search || url.hash ||
      (url.protocol!=='https:' && !(url.protocol==='http:' && direct(url))))
    throw new Error('Invalid endpoint')
  return url
}

function label(value) {
  if (typeof value!=='string' || !value.trim() || value.length>256) throw new Error('Invalid name')
  return value
}

async function agentCard(url, signal,dispatcher) {
  const response=await fetch(url,{signal,dispatcher,redirect:'error',headers:{accept:'application/json'}})
  if (!response.ok) throw new Error('Card unavailable')
  let raw=''
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    raw+=chunk
    if(raw.length>262144) throw new Error('Card too large')
  }
  const card=JSON.parse(raw)
  if (!Array.isArray(card.skills) || card.skills.length>500 || !card.supportedInterfaces?.length)
    throw new Error('Expected A2A v1 card')
  return {name:label(card.name),host:url.host,version:label(card.version),
    rows:card.skills.map(skill=>({name:label(skill.name),detail:label(skill.id)}))}
}

export function upstream(value,signal,token){
  const url=dashboardURL(value)
  return transport(url,signal,direct(url)?undefined:internet,token)
}

function transport(url,signal,dispatcher,token){
  return new StreamableHTTPClientTransport(url,{
    ...(token&&{requestInit:{headers:{Authorization:'Bearer '+token}}}),
    fetch:(input,init)=>fetch(input,{...init,dispatcher,redirect:'error',signal:AbortSignal.any([signal,...(init.signal?[init.signal]:[])])}),
  })
}

async function mcpTools(url,signal,dispatcher,token) {
  const client=new Client({name:'Operations directory',version:'1.0.0'})
  const http=transport(url,signal,dispatcher,token)
  try {
    await client.connect(http,{signal})
    return await listMcpTools(client,url.host,signal)
  } finally {
    if(http.sessionId) await http.terminateSession().catch(()=>{})
    await client.close()
  }
}

export async function listMcpTools(client,host,signal) {
  let cursor
  const rows=[]
  for(let page=0;page<10;page++){
    const result=await client.listTools({cursor},{signal})
    for(const t of result.tools){
      const row={name:label(t.name),detail:t.annotations?.readOnlyHint?'Read-only hint':'Access unspecified'}
      if(rows.some(r=>r.name===row.name)) throw Error('Duplicate tool name')
      if(t.annotations?.readOnlyHint){
        // Keep field names for the existing owner review. Never forward schema
        // examples, defaults or arbitrary server instructions to the agent.
        const fields=schema=>Object.keys(schema?.properties||{}).filter(k=>/^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$/.test(k)).slice(0,12)
        row.inputs=fields(t.inputSchema)
        row.outputs=fields(t.outputSchema)
        row.digest=createHash('sha256').update(JSON.stringify(t)).digest('hex')
      }
      rows.push(row)
    }
    if(rows.length>500) throw new Error('Too many tools')
    cursor=result.nextCursor
    if(!cursor) {
      const server=client.getServerVersion()
      // MCP allows an empty version, and the Python SDK sends one by default.
      return {name:label(server.name),host,version:server.version&&label(server.version),rows}
    }
  }
  throw new Error('Tool listing incomplete')
}

export async function runtimes(client,region,signal) {
  const rows=[]
  let nextToken
  for(let page=0;page<10;page++) {
    const result=await client.send(new ListAgentRuntimesCommand({maxResults:50,nextToken}),{abortSignal:signal})
    for(const runtime of result.agentRuntimes) {
      rows.push({name:label(runtime.agentRuntimeName),detail:label(runtime.status)+' · '+label(runtime.agentRuntimeId)})
    }
    nextToken=result.nextToken
    if(!nextToken) return {name:'Amazon Bedrock AgentCore',host:region,rows}
  }
  throw new Error('Runtime listing incomplete')
}

export async function readSource(source,env=process.env,signal=AbortSignal.timeout(12000)) {
  if(!Object.hasOwn(configured(env),source) || !configured(env)[source]) throw new Error('Not configured')
  if(source==='a2a') return agentCard(endpoint(env.EA_A2A_CARD_URL),signal)
  if(source==='mcp') return mcpTools(endpoint(env.EA_MCP_URL),signal)
  const region=env.EA_AGENTCORE_REGION
  const client=new BedrockAgentCoreControlClient({region,credentials:fromIni({profile:env.EA_AGENTCORE_PROFILE}),
    ignoreConfiguredEndpointUrls:true,maxAttempts:1})
  try { return await runtimes(client,region,signal) }
  finally { client.destroy() }
}
