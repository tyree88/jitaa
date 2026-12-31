// What the dashboard needs before anybody outside this machine can reach it. Without EA_PUBLIC_URL it stays local.
import {join} from 'node:path'
import {loadPrincipals} from './principals.mjs'

export function deployment(env=process.env){
  const {EA_PUBLIC_URL:address,EA_LISTEN:listen='127.0.0.1',EA_OWNER_KEYS:owners,EA_DATA_DIR:folder}=env
  if(!address){
    if(env.EA_LISTEN) throw Error('EA_LISTEN needs EA_PUBLIC_URL, because only a deployed dashboard asks its owners to sign in')
    return
  }
  const url=URL.canParse(address)?new URL(address):undefined
  if(!url||url.href!==url.origin+'/'||url.protocol!=='https:'&&
      !(url.protocol==='http:'&&['localhost','127.0.0.1'].includes(url.hostname)))
    throw Error('EA_PUBLIC_URL must be an https:// address without a path. Only localhost can use http://')
  if(!owners||!folder) throw Error('EA_PUBLIC_URL needs EA_OWNER_KEYS and EA_DATA_DIR')
  try{loadPrincipals(owners).authorize('','')}catch{
    throw Error('No owner can sign in with '+owners+'. Create a key first: node owner-key.mjs <name>')
  }
  return {origin:url.origin,secure:url.protocol==='https:',listen,file:join(folder,'feeds.sqlite')}
}
