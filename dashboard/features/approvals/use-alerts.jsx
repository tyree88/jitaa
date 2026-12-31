import {useEffect,useRef,useState} from 'react'
import {Button} from '../../ui/button'

const offered=()=>typeof Notification!=='undefined'

// An agent waits 45 seconds, so an owner who looks at another tab has to hear of it.
export function useAlerts(sources,open){
  const known=useRef(new Set())
  const waiting=sources.filter(s=>s.state==='Needs approval').map(s=>({id:s.gateway.request,text:s.name+' asks for '+s.gateway.requestedTool}))
  const key=waiting.map(w=>w.id).join()
  useEffect(()=>{
    const title=document.title.replace(/^\(\d+\) /,'')
    document.title=(waiting.length?'('+waiting.length+') ':'')+title
    const fresh=waiting.filter(w=>!known.current.has(w.id))
    known.current=new Set(waiting.map(w=>w.id))
    if(!fresh.length||document.hasFocus()||!offered()||Notification.permission!=='granted') return
    try{
      // One tag, so that many requests are one alert.
      const alert=new Notification(waiting.length>1?waiting.length+' requests wait for your approval':fresh[0].text,
        {body:'An agent waits 45 seconds for an answer.',tag:'jitaa',renotify:true})
      alert.onclick=()=>{window.focus();open();alert.close()}
    }catch{} // Some phones allow alerts of installed apps only. The title still counts.
  },[key])
}

export function AlertButton(){
  const [state,set]=useState(()=>offered()?Notification.permission:'denied')
  if(state!=='default') return null
  return <Button onClick={async()=>set(await Notification.requestPermission())}>Turn on alerts</Button>
}
