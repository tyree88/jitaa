import protobuf from 'protobufjs'
import {gunzipSync} from 'node:zlib'

// Wire projection of opentelemetry-proto ExportTraceServiceRequest. Unused
// fields (including span names, status messages, events and links) are skipped.
const schema=protobuf.parse(`
  syntax="proto3";
  message Value { string stringValue = 1; }
  message Field { string key = 1; Value value = 2; }
  message Resource { repeated Field attributes = 1; }
  message Status { int32 code = 3; }
  message Span {
    bytes traceId = 1; bytes spanId = 2; bytes parentSpanId = 4;
    fixed64 startTimeUnixNano = 7; fixed64 endTimeUnixNano = 8;
    repeated Field attributes = 9; Status status = 15;
  }
  message Scope { repeated Span spans = 2; }
  message Group { Resource resource = 1; repeated Scope scopeSpans = 2; }
  message Batch { repeated Group resourceSpans = 1; }
`).root.lookupType('Batch')

const limit=2*1024*1024
function id(value,length) {
  const s=value instanceof Uint8Array ? Buffer.from(value).toString('hex') : value
  if(typeof s!=='string'||s.length!==length||!/^[0-9a-f]+$/i.test(s)||/^0+$/.test(s)) throw Error()
  return s.toLowerCase()
}
function nano(value) {
  const s=String(value)
  if(!/^[1-9][0-9]{0,19}$/.test(s) || BigInt(s)>18446744073709551615n) throw Error()
  return BigInt(s)
}
function labels(attributes=[]) {
  const values=new Map()
  for(const a of attributes){
    const text=a.value?.stringValue
    if(typeof text==='string' && /^[\p{L}\p{N}_.:/ @-]{1,160}$/u.test(text)) values.set(a.key,text)
  }
  return key=>values.get(key)
}

export function spans(body,binary=false) {
  const payload=binary?schema.decode(body):JSON.parse(body)
  if(!Array.isArray(payload?.resourceSpans)) throw Error()
  const rows=[]
  for(const group of payload.resourceSpans){
    const resource=labels(group.resource?.attributes)
    for(const scope of group.scopeSpans) for(const span of scope.spans){
      const attr=labels(span.attributes)
      const start=nano(span.startTimeUnixNano),end=nano(span.endTimeUnixNano)
      if(end<start||rows.length>=1024) throw Error()
      const trace=id(span.traceId,32),spanId=id(span.spanId,16)
      const parent=span.parentSpanId?.length?id(span.parentSpanId,16):undefined
      const tool=attr('gen_ai.tool.name')||attr('mcp.tool.name')
      const agent=attr('gen_ai.agent.name')||resource('gen_ai.agent.name')
      const service=resource('service.name')
      const method=attr('mcp.method.name')||attr('rpc.method')||attr('http.request.method')
      const operation=attr('gen_ai.operation.name')||method||(tool?'Tool span':'Span')
      const target=tool||attr('gen_ai.request.model')||attr('server.address')||
        attr('db.system.name')||attr('k8s.pod.name')||resource('k8s.pod.name')||'Unspecified'
      rows.push({kind:'Trace',trace,spanId,parent,agent,service,actor:agent||service||'Unspecified',
        operation,target,method,server:attr('server.address'),podUid:resource('k8s.pod.uid'),
        result:span.status?.code===2?'Error':span.status?.code===1?'OK':'Unset',
        at:Number(end/1000000n),duration:Number(end-start)/1000000})
    }
  }
  return rows
}

export async function receive(req,res,accept) {
  const type=req.headers['content-type']?.split(';')[0]
  const binary=type==='application/x-protobuf'
  const encoding=req.headers['content-encoding']||'identity'
  if((!binary && type!=='application/json')||!['gzip','identity'].includes(encoding)) {
    res.writeHead(415);return res.end()
  }
  const buffers=[]
  let size=0
  for await(const part of req){
    size+=part.length
    if(size>limit){res.writeHead(413);return res.end()}
    buffers.push(part)
  }
  let rows
  try {
    const buf=Buffer.concat(buffers)
    rows=spans(encoding==='gzip'?gunzipSync(buf,{maxOutputLength:limit}):buf,binary)
  }catch{res.writeHead(400);return res.end()}
  if(!accept(rows)){res.writeHead(403);return res.end()}
  res.writeHead(200,{'content-type':type,'cache-control':'no-store'})
  res.end(binary?Buffer.alloc(0):'{}')
}
