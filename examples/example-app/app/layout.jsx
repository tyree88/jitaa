import '@fontsource-variable/archivo/wdth.css'
import '@fontsource/chivo-mono/latin-400.css'
import '@xyflow/react/dist/style.css'
import './style.css'

export const metadata = {
  title: 'Ephemeral Agents · Playground',
  description: 'Run a guided investigation with real workers and revocable permissions.',
}

export default function Layout({ children }) {
  return <html lang="en"><body>{children}</body></html>
}
