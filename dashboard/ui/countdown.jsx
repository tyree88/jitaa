import {useEffect,useState} from 'react'

export function useNow(){
  const [now,set]=useState(Date.now)
  useEffect(()=>{
    const timer=setInterval(()=>set(Date.now()),1000)
    return ()=>clearInterval(timer)
  },[])
  return now
}

export function Countdown({deadline}){
  const now=useNow()
  const remaining=Math.max(0,Math.ceil((deadline-now)/1000))
  return <code>{remaining?Math.floor(remaining/60)+':'+String(remaining%60).padStart(2,'0')+' left':'Time is over'}</code>
}

export function Remaining({until}) {
  const [,tick] = useState(0)
  useEffect(()=>{const id=setInterval(()=>tick(n=>n+1),500);return ()=>clearInterval(id)},[])
  return <code>{Math.max(0,Math.ceil((until-Date.now())/1000))}s left</code>
}
