// A state with a dot that is lit while it is live.
export function Badge({live,children}){
  return <code className="ivTag"><i data-live={live}/>{children}</code>
}
