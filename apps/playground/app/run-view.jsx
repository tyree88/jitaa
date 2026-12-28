import { useState } from 'react'
import { examples, presets } from '../runtime/examples.mjs'

export function steps(example) {
  return {
    idle: [example.question, example.task, ['start', 'Start investigation']],
    proposal: ['Approve two specialists?', example.task + ' Approval starts both workers with separate five-minute permissions.', ['approve', 'Approve both'], ['deny', 'Deny request']],
    automatic: ['Agents running automatically', 'Use Operations to revoke either assignment before publication.'],
    ready: ['Let both agents read', 'Both workers are verified. Let each check its assigned data, or revoke A before it sees any data.', ['read', 'Run both checks'], ['revoke', 'Revoke A first']],
    raced: ['A’s read finished. Its result stayed private.', 'The owner revoked A after the lookup but before the tool returned data. Select each worker to compare release counts.', ['finish', 'Stop workers']],
    partial: ['One finding is ready', 'The other specialist could not provide a verified answer. You can still publish the verified finding or stop both workers.', ['publishPeer', 'Publish verified finding'], ['finish', 'End run']],
    observed: ['Now revoke Agent A', 'Each agent received its data. Revoking A now can still prevent its finding from reaching you. It cannot erase what A already saw.', ['revoke', 'Revoke Agent A'], ['publish', 'Publish both']],
    revoked: ['Is A really locked out?', 'A is still running with a verified identity. Try the same read again and compare its access with B’s.', ['retry', 'Retry both checks']],
    compared: ['A lost access. B continued.', 'A’s retry made zero new reads. B could still deliver a finding. Give A a fresh assignment to reuse the same worker.', ['renew', 'Reapprove A'], ['finish', 'End run']],
    renewed: ['Same worker, fresh permission', 'The original assignment is still revoked. A can read again using its new assignment.', ['readAgain', 'Run A again']],
    delivered: ['Review the results', 'Both findings were verified. A negative finding still counts as a result. The workers are still running. Stop them and watch their identities retire.', ['finish', 'Stop workers']],
    finished: ['Investigation complete', 'Inspect the event history or start a new run to try a different decision.', ['start', 'New investigation']],
    expired: ['The deadline passed', 'Permission expired. Any pending result for that assignment stays private. Stop the workers to end the run.', ['finish', 'Stop workers']],
    unavailable: ['Access could not be verified', 'The tool could not reach the verifier or authority. It refused the request. Check the event for the exact reason.', ['finish', 'Stop workers']],
    inconclusive: ['Review inconclusive', 'A required answer is missing. Any published finding still stands. End the run to retire the workers.', ['finish', 'End run']],
    failed: ['Investigation interrupted', 'The host could not verify the next step. Check the last confirmed event, then end this run.', ['finish', 'End run']],
  }
}

const labels = {
  scheduled: 'Both workers initialized', checking: 'Checking assigned resource', prepared: 'Finding ready for review',
  revoking: 'Owner requested revocation', tooLate: 'Already completed', skippedGrant: 'Access stopped before grant',
  review: 'Publication window opened', retiring: 'Stopping workers',
  disconnected: 'Worker disconnected', selected: 'Qwen selected the region tool', assessed: 'Qwen assessed the released region', inconclusive: 'Model decision unavailable',
  expired: 'Assignment expired', unavailable: 'Decision unavailable',
  proposed: 'Discovery proposed two checks', approved: 'Owner approved both reviews',
  declined: 'Owner declined. No workers started.', started: 'Worker started', bound: 'Identity verified',
  blockedRelease: 'Region withheld from worker', granted: 'Read access granted', allowed: 'Tool permitted read', denied: 'Tool denied read',
  lookup: 'Provider read recorded', released: 'Region released to worker', revoked: 'Access revoked',
  published: 'Finding delivered', withheld: 'Finding withheld', exited: 'Worker exited',
  cleanupFailed: 'Fixture cleanup unconfirmed', exitFailed: 'Shutdown unconfirmed', failure: 'Run interrupted',
}
export const modelErrors = {
  missing_weights: 'The local Qwen file is missing. Follow the model setup in the example README.',
  invalid_weights: 'The model file did not match the pinned checksum.',
  model_unavailable: 'The host could not start llama-server. Check the local model setup.',
  no_proposal: 'Qwen did not propose the required checks.',
  contradiction: 'The model’s answer conflicted with the authorized evidence. The host withheld it.',
  timeout: 'Inference timed out.',
  invalid_selection: 'Qwen did not select the expected tool and resource.',
  invalid_reply: 'Qwen returned an invalid or unsupported answer.',
  // What the host needs before it can start, see EA_HOST in the README.
  rust_service_required: 'The Rust service is required and did not start. Build it with “cargo build --manifest-path rust/service/Cargo.toml --locked” from the repository root, or set EA_RUST_SERVICE to that binary.',
  rust_unserved_live: 'The Rust host does not serve Live Qwen. Choose Guided, or start the application without EA_HOST=rust.',
  rust_unserved_postgres: 'The Rust host does not serve PostgreSQL. Choose synthetic data, or start the application without EA_HOST=rust.',
  rust_unserved_north: 'The Rust host does not serve the north region. Start the application without EA_HOST=rust.',
  rust_unserved_recoveryFile: 'The Rust host does not serve SQLite recovery. Start the application without EA_HOST=rust.',
  rust_unserved_conflict: 'The Rust host does not serve SQLite recovery. Start the application without EA_HOST=rust.',
  host_unknown: 'EA_HOST names no host. Set it to “python” or “rust”, or leave it out.',
}

export function eventLabel(event) {
  if (event.kind === 'denied' && event.reason === 'cancelled') return 'Tool denied read · access revoked'
  if (event.mode === 'Qwen') {
    if (event.kind === 'proposed') return 'Qwen proposed the review'
    if (event.kind === 'assessed') return 'Host verified the model assessment'
    if (event.kind === 'selected' && event.example !== 'storage') return 'Qwen selected the status tool'
    if (event.reason === 'contradiction') return 'Host withheld conflicting assessment'
  }
  const label = labels[event.kind] || event.kind
  return event.example === 'storage' ? label : label.replace('Region', 'Status')
}

export function useSetup(latest, initial = 'storage') {
  const [provider, setProvider] = useState('Synthetic')
  const [selection, setChoice] = useState()
  const choice = selection ?? latest?.example ?? initial
  const [preset, setPreset] = useState('standard')
  return { provider, setProvider, choice, setChoice, preset, setPreset, latest }
}

export function Setup({ setup, pending }) {
  const { provider, setProvider, choice, setChoice, preset, setPreset, latest } = setup
  const live = provider.startsWith('Qwen')
  return <>
    <label className="source">{latest ? 'Next example' : 'Example'}
      <select disabled={pending} value={choice} onChange={e => { setChoice(e.target.value); setPreset('standard'); setProvider(live ? 'Qwen' : 'Synthetic') }}>
        {Object.entries(examples).map(([id, item]) => <option key={id} value={id}>{item.title}</option>)}
      </select>
    </label>
    {presets[choice] && <label className="source">Test data
      <select disabled={pending} value={preset} onChange={e => setPreset(e.target.value)}>
        {Object.entries(presets[choice]).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
      </select>
    </label>}
    {choice === 'storage' && <label className="source">{live ? 'Test data' : 'Data source'}
      <select disabled={pending} value={provider} onChange={e => setProvider(e.target.value)}>
        {live ? <>
          <option value="Qwen">Original row</option>
          <option value="QwenChanged">Changed row</option>
        </> : <>
          <option value="Synthetic">In memory</option>
          <option value="PostgreSQL">PostgreSQL · Docker</option>
        </>}
      </select>
    </label>}
  </>
}
