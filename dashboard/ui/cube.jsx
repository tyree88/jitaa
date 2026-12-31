export function Cube({kind}) {
  return <svg className="wkCube" data-kind={kind} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
    <path d="M12 2 21 7v10l-9 5-9-5V7Z M3 7l9 5 9-5 M12 12v10"/>
    {kind !== 'Pod' && <path d="M7.5 4.5l9 5v5 M7.5 9.5l9-5"/>}
  </svg>
}
