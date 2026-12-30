import {useEffect,useRef} from 'react'

// Loads now, again within 2 seconds of a new event, and at least each 30 seconds. A busy stream cannot hold it back.
export function useRefresh(load,key,newest){
  const latest=useRef(),job=useRef()
  latest.current=newest
  job.current=load
  useEffect(()=>{
    let on=true,seen=latest.current,quiet=0
    const run=()=>{
      seen=latest.current
      quiet=0
      job.current(()=>on)
    }
    // The wait is for someone who types.
    const first=setTimeout(run,200),timer=setInterval(()=>{if(latest.current!==seen||++quiet>=15) run()},2000)
    return ()=>{on=false;clearTimeout(first);clearInterval(timer)}
  },[key])
}
