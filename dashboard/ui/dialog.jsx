import {useEffect,useRef} from 'react'

// A modal dialog. The owner cannot leave it while `busy`.
export function Dialog({label,busy,close,className,children}){
  const dialog=useRef()
  useEffect(()=>{dialog.current.showModal()},[])
  return <dialog ref={dialog} className={['netDialog',className].filter(Boolean).join(' ')} aria-label={label}
    onCancel={e=>{e.preventDefault();if(!busy) close()}}>{children}</dialog>
}
