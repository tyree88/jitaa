import {useEffect,useState} from 'react'
import {merge} from '../live-graph/network.mjs'

export function useFeeds(ready){
  const [data,setData]=useState({sources:[],events:[],decisions:[],state:'Connecting'})
  useEffect(()=>{
    if(!ready) return
    setData(prev=>({...prev,state:'Connecting'}))
    const stream=new EventSource('/ops/feeds')
    stream.onmessage=({data})=>{
      const message=JSON.parse(data)
      setData(previous=>({...merge(previous,message),state:'Connected',at:Date.now()}))
    }
    // The browser tries again by itself, but not after a refusal: a new host does not know this session.
    stream.onerror=()=>setData(previous=>({...previous,state:'Disconnected',closed:stream.readyState===EventSource.CLOSED}))
    return ()=>stream.close()
  },[ready])
  return data
}
