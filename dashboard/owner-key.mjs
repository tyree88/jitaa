// Adds one owner to the file in EA_OWNER_KEYS and prints their key once. The file keeps only its hash.
import {createHash,randomBytes} from 'node:crypto'
import {existsSync,mkdirSync,readFileSync,renameSync,writeFileSync} from 'node:fs'
import {dirname} from 'node:path'
import {keyVerifier} from './server/principals.mjs'

const file=process.env.EA_OWNER_KEYS
const [principal,workspace='main',...rest]=process.argv.slice(2)
if(!file||!principal||rest.length){
  console.error('Usage: EA_OWNER_KEYS=<file> node owner-key.mjs <name> [workspace]')
  process.exit(2)
}
const key=randomBytes(32).toString('hex')
// A random key of this length needs no slow hash, and a slow one would let anybody keep the host busy with wrong keys.
const entry={principal,keyHash:'sha256$'+createHash('sha256').update(key).digest('hex'),workspaces:[workspace]}
const saved=existsSync(file)?JSON.parse(readFileSync(file,'utf8')):[]
const owners=[...(Array.isArray(saved)?saved:saved.owners),entry]
try{keyVerifier(owners)}catch(error){
  console.error(error.message+'. Nothing was changed.')
  process.exit(1)
}
mkdirSync(dirname(file),{recursive:true,mode:0o700})
writeFileSync(file+'.new',JSON.stringify({owners},null,2)+'\n',{mode:0o600})
renameSync(file+'.new',file)
console.error('Added '+principal+' to workspace '+workspace+'. Restart the dashboard if it runs, which ends all access. Owner key, shown once:')
console.log(key)
