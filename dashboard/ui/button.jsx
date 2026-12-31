const kinds={primary:'opPrimary',stop:'gwRevoke'}

// `primary` is the main action of a group. `stop` ends access.
export function Button({kind,...props}){
  return <button className={kinds[kind]} {...props}/>
}
