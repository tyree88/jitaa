import {setTimeout as delay} from 'node:timers/promises'

export async function until(what,fn,ms=20000){
  for(const end=Date.now()+ms;Date.now()<end;await delay(10)){
    const value=await fn()
    if(value) return value
  }
  throw Error('Timed out: '+what)
}
