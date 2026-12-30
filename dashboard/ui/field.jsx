// A labelled input. `as` makes it a select or a textarea.
export function Field({label,as:Control='input',...props}){
  return <label>{label}<Control {...props}/></label>
}

export function Check({className,children,...props}){
  return <label className={className}><input type="checkbox" {...props}/>{children}</label>
}
