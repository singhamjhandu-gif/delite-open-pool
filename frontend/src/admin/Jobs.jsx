import { useCallback, useEffect, useState } from 'react'
import { apiBlob } from '../api.js'

const ORDER = ['CLAIMED', 'PICKED_UP', 'SUBMITTED', 'IN_PROGRESS', 'OPEN', 'CLEARED_FOR_PAYOUT', 'FALLBACK', 'CANCELLED', 'DONE']
const SLOTS = [['new_battery_sn', 'New battery'], ['old_battery_sn', 'Old battery'], ['vehicle_plate', 'Plate'], ['payment_proof', 'Payment']]
const time = (value) => new Date(value).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' })

export default function Jobs({ call, token, setMessage }) {
  const [jobs, setJobs] = useState([])

  const load = useCallback(async () => {
    const result = await call('/jobs')
    if (result) setJobs(result.jobs)
  }, [call])

  useEffect(() => {
    load()
    const timer = setInterval(load, 10000)
    return () => clearInterval(timer)
  }, [load])

  const act = async (job, action, body, ok) => {
    const result = await call(`/jobs/${job.id}/${action}`, { method: 'POST', body })
    if (result) setMessage(ok)
    await load()
    return result
  }

  const sorted = [...jobs].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status))
  return (
    <>
      <NewJob call={call} reload={load} setMessage={setMessage} />
      {sorted.length === 0 && <p className="empty">No jobs yet</p>}
      {sorted.map((job) => <JobCard key={`${job.id}-${job.status}`} job={job} act={act} token={token} />)}
    </>
  )
}

function NewJob({ call, reload, setMessage }) {
  const blank = { station: '', area: '', distance_km: '', job_type: '', battery_class: '', battery_model: '', customer_name: '', customer_phone: '', maps_url: '', manual_boost_inr: 0 }
  const [form, setForm] = useState(blank)
  const [types, setTypes] = useState([])
  useEffect(() => {
    call('/rate-card').then((card) => card && setTypes(Object.keys(card.job_types)))
  }, [call])

  const field = (key, label, props) => (
    <label>{label}<input value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} {...props} /></label>
  )
  const submit = async (event) => {
    event.preventDefault()
    const body = {
      ...form, distance_km: Number(form.distance_km), manual_boost_inr: Number(form.manual_boost_inr),
      battery_class: form.battery_class || null, battery_model: form.battery_model || null,
    }
    const job = await call('/jobs', { method: 'POST', body })
    if (!job) return
    setMessage(`${job.id} pushed to the open pool at ₹${job.payout_snapshot.max_potential_inr}`)
    setForm(blank)
    reload()
  }

  return (
    <details className="card">
      <summary><strong>New job</strong></summary>
      <form onSubmit={submit}>
        {field('station', 'Station code', { placeholder: 'HUB-BZA', required: true })}
        {field('area', 'Area (locality only, shown before claim)', { required: true })}
        {field('distance_km', 'Hub to site distance (km)', { type: 'number', step: '0.1', min: 0, required: true })}
        <label>Job type
          <select required value={form.job_type} onChange={(e) => setForm({ ...form, job_type: e.target.value })}>
            <option value="" disabled>Choose</option>
            {types.map((type) => <option key={type}>{type}</option>)}
          </select>
        </label>
        {field('battery_class', 'Battery class (optional)')}
        {field('battery_model', 'Battery model (optional)')}
        {field('customer_name', 'Customer name', { required: true })}
        {field('customer_phone', 'Customer phone', { inputMode: 'tel', required: true })}
        {field('maps_url', 'Customer Google Maps link', { type: 'url', required: true })}
        {field('manual_boost_inr', 'Urgency boost ₹', { type: 'number', min: 0 })}
        <button className="primary">Push to open pool</button>
      </form>
    </details>
  )
}

function JobCard({ job, act, token }) {
  const pay = job.payout_snapshot
  return (
    <article className="card">
      <div className="step">{job.status.replaceAll('_', ' ')}</div>
      <div className="line">{job.ticket_id ? `${job.ticket_id} · ` : ''}{job.id}</div>
      <div>{job.job_type} · {job.area} · {job.distance_km} km · {job.station}</div>
      <div className="muted">
        {job.customer_name} {job.customer_phone}
        {job.tech_name && ` · Rider: ${job.tech_name}`}
        {pay && ` · up to ₹${pay.max_potential_inr}${pay.manual_boost_inr ? ` (boost ₹${pay.manual_boost_inr})` : ''}`}
      </div>
      {job.status === 'OPEN' && <OpenActions job={job} act={act} />}
      {job.status === 'CLAIMED' && <ConfirmPickup job={job} act={act} token={token} />}
      {job.status === 'PICKED_UP' && <OtpPanel job={job} act={act} />}
      {['IN_PROGRESS', 'SUBMITTED', 'CLEARED_FOR_PAYOUT'].includes(job.status) && <Proofs job={job} token={token} />}
      {job.status === 'SUBMITTED' && <VerifyReturn job={job} act={act} />}
      {job.status === 'CLEARED_FOR_PAYOUT' && <div className="line">Payable ₹{job.final_payable_inr}{job.paid_out ? ' · paid' : ''}</div>}
    </article>
  )
}

function OpenActions({ job, act }) {
  const [custom, setCustom] = useState('')
  const current = job.payout_snapshot?.manual_boost_inr ?? 0
  const boost = (amount) => act(job, 'boost', { manual_boost_inr: amount }, `Boost set to ₹${amount}`)
  return (
    <>
      <div className="pair">
        {[25, 50, 100].map((n) => <button key={n} onClick={() => boost(current + n)}>+₹{n}</button>)}
      </div>
      <div className="pair">
        <input aria-label="Custom total boost" placeholder="Total boost ₹" inputMode="numeric" value={custom} onChange={(e) => setCustom(e.target.value.replace(/\D/g, ''))} />
        <button disabled={custom === ''} onClick={() => boost(Number(custom))}>Set boost</button>
      </div>
      <button onClick={() => window.confirm(`Cancel ${job.id}?`) && act(job, 'cancel', undefined, 'Job cancelled')}>Cancel job</button>
    </>
  )
}

function ConfirmPickup({ job, act, token }) {
  const [serial, setSerial] = useState('')
  const [kit, setKit] = useState('')
  const [scrap, setScrap] = useState(false)
  const [kitAction, setKitAction] = useState('carry_over')
  const previous = job.drop_and_swap
  const scrapOk = !previous || previous.no_old_battery || previous.scrap_received || scrap
  const carrying = previous && kitAction === 'carry_over'

  const confirm = () => act(job, 'confirm-pickup', {
    battery_serial_out: serial || null,
    kit_id_out: kit || null,
    drop_and_swap: previous ? { previous_job_id: previous.previous_job_id, scrap_received: scrap, kit_action: kitAction } : null,
  }, 'Pickup confirmed. Send the Arrival OTP to the customer.')

  return (
    <>
      <div className="deadline">Due at store by {time(job.pickup_deadline)}</div>
      {previous && (
        <fieldset className="swap">
          <legend>Drop-and-Swap: {previous.ticket_id} ({previous.previous_job_id})</legend>
          {previous.has_old_battery_photo && <Photo token={token} jobId={previous.previous_job_id} slot="old_battery_sn" label="Expected old battery" />}
          {previous.no_old_battery && <p>No old battery: {previous.no_old_battery_reason}</p>}
          <label className="check">
            <input type="checkbox" disabled={previous.no_old_battery || previous.scrap_received}
              checked={previous.scrap_received || scrap} onChange={(e) => setScrap(e.target.checked)} />
            Mark previous scrap received at store
          </label>
          <div>Tool kit out: <strong>{previous.kit_id_out ?? 'not recorded'}</strong></div>
          <label className="check">
            <input type="radio" name={`kit-${job.id}`} checked={kitAction === 'carry_over'} onChange={() => setKitAction('carry_over')} />
            Carry over existing kit to this job
          </label>
          <label className="check">
            <input type="radio" name={`kit-${job.id}`} checked={kitAction === 'returned'} onChange={() => setKitAction('returned')} />
            Kit returned &amp; swap / no kit needed
          </label>
        </fieldset>
      )}
      <label>New battery serial out<input value={serial} onChange={(e) => setSerial(e.target.value)} /></label>
      {!carrying && <label>Tool kit ID out<input value={kit} onChange={(e) => setKit(e.target.value)} /></label>}
      <button className="primary" disabled={!scrapOk} onClick={confirm}>Confirm store pickup</button>
      <button onClick={() => window.confirm('Release this job back to the pool?') && act(job, 'release', undefined, 'Released to the open pool')}>Release job</button>
    </>
  )
}

function OtpPanel({ job, act }) {
  const [reason, setReason] = useState('')
  return (
    <>
      <div className="line">Arrival OTP for customer: <span className="payout">{job.start_job_otp}</span></div>
      {job.otp_attempts >= 5 && <p className="error">Rider is locked out after 5 wrong tries.</p>}
      <label>Override reason (e.g. customer phone is dead)<input value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      <button disabled={reason.trim().length < 3} onClick={() => act(job, 'override-otp', { reason }, 'OTP overridden')}>Override OTP</button>
    </>
  )
}

function Photo({ token, jobId, slot, label }) {
  const [url, setUrl] = useState('')
  const [error, setError] = useState('')
  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])
  const show = async () => {
    try {
      setUrl(URL.createObjectURL(await apiBlob(`/admin/jobs/${jobId}/proofs/${slot}`, { token })))
    } catch (e) {
      setError(e.message)
    }
  }
  return url
    ? <figure><img src={url} alt={label} /><figcaption>{label}</figcaption></figure>
    : <><button onClick={show}>View: {label}</button>{error && <p className="error">{error}</p>}</>
}

function Proofs({ job, token }) {
  return (
    <>
      {SLOTS.map(([slot, label]) => (job.proofs[slot]
        ? <Photo key={slot} token={token} jobId={job.id} slot={slot} label={label} />
        : <div key={slot} className="muted">{label}: {slot === 'old_battery_sn' && job.no_old_battery ? `none (${job.no_old_battery_reason})` : 'not uploaded'}</div>))}
      {job.payment_ref_utr && <div>Rider's payment ref: {job.payment_ref_utr}</div>}
      {job.arrived_at && <div>Arrived {time(job.arrived_at)} · SLA {job.sla_hit ? 'met' : 'missed'}</div>}
    </>
  )
}

function VerifyReturn({ job, act }) {
  // Only boxes this desk actually touched are sent, so Hub and Accounts cannot overwrite each other.
  const [flags, setFlags] = useState({})
  const [notes, setNotes] = useState({ scrap_condition_note: '', bank_utr_note: '', admin_adjustment_inr: '', adjustment_reason: '' })
  const box = (key, label, forced) => (
    <label className="check">
      <input type="checkbox" disabled={forced} checked={forced || (flags[key] ?? job[key] ?? false)} onChange={(e) => setFlags({ ...flags, [key]: e.target.checked })} />
      {label}
    </label>
  )
  const text = (key, label) => (
    <label>{label}<input value={notes[key]} onChange={(e) => setNotes({ ...notes, [key]: e.target.value })} /></label>
  )
  const save = async () => {
    const body = { ...flags }
    for (const key of ['scrap_condition_note', 'bank_utr_note', 'adjustment_reason']) if (notes[key]) body[key] = notes[key]
    if (notes.admin_adjustment_inr !== '') body.admin_adjustment_inr = Number(notes.admin_adjustment_inr)
    if (await act(job, 'verify-return', body, 'Saved')) setFlags({})
  }
  return (
    <fieldset>
      <legend>Return and payment check</legend>
      {box('scrap_received', job.no_old_battery ? 'Scrap: not applicable (no old battery)' : 'Hub: old scrap received', job.no_old_battery)}
      {text('scrap_condition_note', 'Scrap condition (optional)')}
      {box('kit_returned', job.kit_transferred_to_job_id ? `Kit carried to ${job.kit_transferred_to_job_id}` : `Hub: tool kit ${job.kit_id_out ?? ''} returned`, !!job.kit_transferred_to_job_id)}
      {box('payment_verified_in_bank', 'Accounts: payment seen in the Retail bank account')}
      {text('bank_utr_note', 'Bank UTR (optional)')}
      <label>Adjustment ₹ (optional, may be negative)
        <input type="number" value={notes.admin_adjustment_inr} onChange={(e) => setNotes({ ...notes, admin_adjustment_inr: e.target.value })} />
      </label>
      {text('adjustment_reason', 'Adjustment reason (required with an adjustment)')}
      <button className="primary" onClick={save}>Save checks</button>
    </fieldset>
  )
}
