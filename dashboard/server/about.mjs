// What a process says about itself when it connects: the program in `clientInfo`, which every MCP client sends, and who
// and what it works for in `_meta.jitaa`. It is a claim of the app. It names and groups, and no access follows from it.
import {z} from 'zod'

// Without control, direction and other invisible characters, so that a name cannot look like another one.
const words=max=>z.string().trim().min(1).max(max).regex(/^[^\p{Cc}\p{Cf}\p{Zl}\p{Zp}]+$/u)
const claims=z.strictObject({user:words(80).optional(),purpose:words(200).optional(),parent:z.uuid().optional()})

// Undefined when the claims are not usable. A client that sends none, or a program name we cannot show, still connects.
export function about(params,called){
  const {success,data}=claims.optional().safeParse(params?._meta?.jitaa)
  if(!success) return
  const {name,version}=params?.clientInfo??{},client=words(120).safeParse([name,version].filter(v=>typeof v==='string').join(' '))
  const {parent,...own}=data??{}
  return {...(client.success&&{client:client.data}),...own,...(parent&&{parent,parentName:called(parent)})}
}
