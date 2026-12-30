import { useCallback, useEffect, useState } from 'react'

async function post(path, body) {
  const reply = await fetch(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await reply.json().catch(() => ({}))
  if (!reply.ok) throw Object.assign(new Error(data.error || 'Command rejected'), { status: reply.status, data, revoked: data.revoked })
  return data
}

export function useRun(base='/play') {
  const send = useCallback((path,body)=>post(base+'/'+path,body),[base])
  const [run, setRun] = useState()
  const [auth, setAuth] = useState()
  const [events, setEvents] = useState([])
  const [reconnect, setReconnect] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const latest = events.at(-1)
  useEffect(() => {
    let active = true
    send('session', {}).then(result => {
      if (!active) return
      setRun(result.run)
      setAuth({
        mode: result.mode || 'local',
        authenticated: result.authenticated !== false,
        principal: result.principal ?? null,
        workspace: result.workspace ?? null,
        workspaces: result.workspaces || [],
        trustLimit: result.trustLimit || '',
        deployed: Boolean(result.deployed),
      })
    }).catch(err => {
      if (!active) return
      if (err.data?.mode === 'verified') {
        setRun(null)
        setAuth({ mode: 'verified', authenticated: false, deployed: Boolean(err.data.deployed), unavailable: err.status === 503,
          error: err.status === 503 ? err.message : '' })
      } else {
        setError('Could not reach the local host. Reload to reconnect.')
      }
    })
    return () => { active = false }
  }, [])
  const login = useCallback(async (key, workspace) => {
    const body = { key, ...(workspace ? { workspace } : {}) }
    const result = await send('session', body)
    setRun(result.run)
    setAuth({
      mode: result.mode || 'verified',
      authenticated: true,
      principal: result.principal ?? null,
      workspace: result.workspace ?? null,
      workspaces: result.workspaces || [],
      trustLimit: '',
      deployed: Boolean(result.deployed),
    })
    setError('')
    return result
  }, [send])
  const logout = useCallback(async () => {
    await send('session', { action: 'logout' }).catch(() => {})
    setEvents([])
    setRun(null)
    setAuth(prev => ({ mode: 'verified', authenticated: false, principal: null, workspace: null, workspaces: [], trustLimit: '', deployed: prev?.deployed }))
  }, [send])
  useEffect(() => {
    if (!run) return
    const connection = new EventSource(base+'/events/' + run)
    let count = 0
    connection.onopen = () => setError('')
    connection.onerror = () => setError('Connection interrupted. Waiting for the host to reconnect…')
    function offline() {
      connection.close()
      setError('Connection interrupted. Waiting for the host to reconnect…')
    }
    function online() { setReconnect(value => value + 1) }
    window.addEventListener('offline', offline)
    window.addEventListener('online', online)
    connection.onmessage = ({ data }) => {
      if (data === '[DONE]') return connection.close()
      const event = JSON.parse(data)
      if (event.run !== run || event.seq <= count) return
      if (event.seq !== count + 1) {
        setError('Incomplete timeline. Reload to recover the run.')
        return connection.close()
      }
      count = event.seq
      setEvents(list => list.length >= event.seq ? list : [...list, event])
    }
    return () => {
      connection.close()
      window.removeEventListener('offline', offline)
      window.removeEventListener('online', online)
    }
  }, [run, reconnect])
  // Independent of the ordinary step guard. The host validates the session,
  // run and observed automatic phase, and streams the authoritative result.
  async function interrupt(alias) {
    try {
      await send('action', { run, seq:latest.seq, action:alias === 'a' ? 'revokeA' : 'revokeB' })
    } catch (err) {
      // The stream may already contain another tab's request or a terminal event.
      if (err.status !== 409) setError('Revocation unconfirmed. Reload to check the host.')
    }
  }
  async function decide(command, alias) {
    try {
      await send('action', {run, seq:latest.seq, action:command + alias.toUpperCase()})
    } catch (err) {
      if (err.status !== 409) setError('Decision unconfirmed. Reload to check the host.')
    }
  }
  async function act(action, provider, example, preset) {
    setBusy(true)
    try {
      if (['start','research','workloads'].includes(action)) {
        const result = action !== 'start' ? await send(action, {run, ...provider}) :
          await send('start', { run, provider, example, preset })
        setEvents([])
        setRun(result.run)
      } else {
        await send('action', { run, seq: latest.seq, action })
      }
    } catch (error) {
      if(error.status===422) return setError('The selected model is no longer available. Reconnect to refresh the model list.')
      setError('The host rejected that action. Reload to check the current run.')
    } finally {
      setBusy(false)
    }
  }
  const waiting = run === undefined || (run && !['checkpoint', 'proposed'].includes(latest?.kind))
  return { send, run, auth, login, logout, events, latest, act, interrupt, decide, error, pending: busy, busy: busy || waiting || Boolean(error) }
}
