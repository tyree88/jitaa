const icons = {
  'Live graph': 'M2 12h4l3-9 5 18 3-9h5',
  Access: 'M12 2 4 5v6c0 5 3.4 8.6 8 11 4.6-2.4 8-6 8-11V5zM9 12l2 2 4-4',
  Activity: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01',
  Connections: 'M3 7h6v6H3zM15 11h6v6h-6zM9 10h4V7h5v4M6 13v5h6v-4h3',
  'Access map': 'M5 12h6m0 0 5-7m-5 7 5 7M1 10h4v4H1zM16 3h5v5h-5zM16 16h5v5h-5z',
  Requests: 'M3 6h18v13H3zM3 12h5l2 3h4l2-3h5',
  Resources: 'm12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
  Search: 'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0zm-2 6 6 6',
  menu: 'M3 6h18M3 12h18M3 18h18',
  Research: 'M4 3h12l4 4v14H4zM8 10h8M8 14h8M8 18h5',
  Overview: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  Decisions: 'M2 12h5l3-8 4 16 3-8h5',
  Assignments: 'M12 2 3 6v6q1 7 9 10 8-3 9-10V6zM8 12l3 3 5-6',
  Workers: 'm12 2 9 5v10l-9 5-9-5V7zm-9 5 9 5 9-5m-9 5v10',
  Replay: 'M4 10a9 9 0 1 1 1 7M4 4v6h6m2-3v6l4 2',
  export: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  next: 'M9 5l7 7-7 7', back: 'M15 5l-7 7 7 7', close: 'M5 5l14 14M5 19 19 5', play: 'M6 4v16l14-8Z',
}

export function Icon({ name, size = 17 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]}/></svg>
}

export function download(events) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify(events, null, 2)], { type: 'application/json' }))
  link.download = 'run-' + events[0].run + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 2000)
}
