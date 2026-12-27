// Application-configured principal verifier (#203 / OPS02).
// Owners authenticate with keys stored only as salted scrypt (or sha256) hashes.
// Plaintext keys are rejected in configuration and never persisted or logged.
import {createHash,randomBytes,scryptSync,timingSafeEqual} from 'node:crypto'
import {readFileSync} from 'node:fs'

const principalPattern=/^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,63}$/
const workspacePattern=/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/
const scryptPattern=/^scrypt\$([0-9a-f]{32})\$([0-9a-f]{64})$/
const sha256Pattern=/^sha256\$([0-9a-f]{64})$/
const scryptOpts={N:16384,r:8,p:1}

class VerifierUnavailableError extends Error {
  constructor(message='Principal verifier unavailable'){
    super(message)
    this.name='VerifierUnavailableError'
  }
}

export function hashOwnerKey(key){
  if(typeof key!=='string'||key.length<16||key.length>256||/[\u0000-\u001f\u007f]/.test(key))
    throw new Error('Owner key must be 16 to 256 printable characters')
  const salt=randomBytes(16).toString('hex')
  const derived=scryptSync(key,salt,32,scryptOpts).toString('hex')
  return `scrypt$${salt}$${derived}`
}

function verifyOwnerHash(key,stored){
  if(typeof key!=='string'||key.length<16||key.length>256||typeof stored!=='string') return false
  let match=scryptPattern.exec(stored)
  if(match){
    const derived=scryptSync(key,match[1],32,scryptOpts)
    return timingSafeEqual(derived,Buffer.from(match[2],'hex'))
  }
  match=sha256Pattern.exec(stored)
  if(match){
    const derived=createHash('sha256').update(key).digest()
    return timingSafeEqual(derived,Buffer.from(match[1],'hex'))
  }
  return false
}

function unavailableVerifier(reason='Principal verifier unavailable'){
  const fail=()=>{throw new VerifierUnavailableError(reason)}
  return {authenticate:fail,authorize:fail}
}

export function keyVerifier(entries){
  if(!Array.isArray(entries)||!entries.length) throw new Error('Expected a non-empty list of owner entries')
  const records=entries.map(entry=>{
    if(!entry||typeof entry!=='object'||Array.isArray(entry)) throw new Error('Invalid owner entry')
    if('key' in entry) throw new Error('Store owner keys as hashes, never plaintext')
    const {principal,keyHash,workspaces,active=true}=entry
    if(typeof principal!=='string'||!principalPattern.test(principal)) throw new Error('Invalid principal')
    if(typeof keyHash!=='string'||(!scryptPattern.test(keyHash)&&!sha256Pattern.test(keyHash)))
      throw new Error('Invalid keyHash format')
    if(!Array.isArray(workspaces)||!workspaces.length||
        !workspaces.every(w=>typeof w==='string'&&workspacePattern.test(w)))
      throw new Error('Invalid workspaces')
    if(typeof active!=='boolean') throw new Error('Invalid active flag')
    return {principal,keyHash,workspaces:[...new Set(workspaces)],active}
  })
  // authorize() knows only the name, so a second active entry would lend its workspaces to the first key.
  const names=records.filter(r=>r.active).map(r=>r.principal)
  if(new Set(names).size!==names.length) throw new Error('One active entry per principal')
  return {
    authenticate(key,workspace){
      if(typeof key!=='string'||key.length<16||key.length>256) return null
      if(workspace!==undefined&&(typeof workspace!=='string'||!workspacePattern.test(workspace))) return {denied:true}
      let matched=null
      for(const record of records){
        const ok=verifyOwnerHash(key,record.keyHash)
        if(ok&&record.active&&!matched) matched=record
      }
      if(!matched) return null
      if(workspace!==undefined&&!matched.workspaces.includes(workspace)) return {denied:true}
      return {
        principal:matched.principal,
        workspace:workspace??matched.workspaces[0],
        workspaces:[...matched.workspaces],
      }
    },
    authorize(principal,workspace){
      if(typeof principal!=='string'||typeof workspace!=='string') return false
      return records.some(r=>r.active&&r.principal===principal&&r.workspaces.includes(workspace))
    },
  }
}

export function loadPrincipals(file){
  try{
    const parsed=JSON.parse(readFileSync(file,'utf8'))
    const entries=Array.isArray(parsed)?parsed:parsed?.owners
    return keyVerifier(entries)
  }catch{
    return unavailableVerifier('Principal configuration could not be loaded')
  }
}
