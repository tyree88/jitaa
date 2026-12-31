import {useLayoutEffect,useRef,useState} from 'react'

function Over({children}){
  const text=useRef()
  useLayoutEffect(()=>text.current.focus(),[])
  return <p className="gwOver" tabIndex={-1} ref={text}>{children}</p>
}

// The row under the focus keeps its place after its item is gone, as a text without a control. So the focus is not lost,
// and no key that the owner presses now reaches the next row.
export function Rows({items,row,over}){
  const [held,hold]=useState()
  const gone=held&&!items.some(item=>item.id===held.item.id)
  const focused=useRef()
  function settle(next){
    focused.current=next
    // Not while a mouse button is down: a row that goes at the press moves the target of the click.
    if(gone&&document.querySelector(':active')) window.addEventListener('mouseup',()=>setTimeout(()=>hold(focused.current)),{once:true})
    else hold(next)
  }
  function leave(e){
    if(document.hasFocus()&&!e.currentTarget.contains(e.relatedTarget)) settle()
  }
  return (gone?items.toSpliced(held.at,0,held.item):items).map((item,at)=><div key={item.id} onFocus={()=>settle({item,at})} onBlur={leave}>
    {gone&&item===held.item?<Over>{over(item)}</Over>:row(item)}</div>)
}
