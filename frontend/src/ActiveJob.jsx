import { useState } from 'react'
import { api } from './api.js'
import { compress } from './compress.js'
import { fill } from './i18n.js'

const REASONS = ['customer_kept', 'no_old_battery_present', 'other']

export function Payout({ t, job }) {
  return (
    <>
      <div className="payout">₹{job.payout}</div>
      {job.sla_bonus_inr > 0 && <div className="muted">{fill(t.onTimeBonus, { amount: job.sla_bonus_inr, mins: job.sla_mins })}</div>}
      {job.surge_inr > 0 && <div className="muted">{fill(t.surge, { amount: job.surge_inr })}</div>}
      {job.manual_boost_inr > 0 && <div className="boost">{fill(t.boost, { amount: job.manual_boost_inr })}</div>}
    </>
  )
}

export function JobLines({ t, job }) {
  return (
    <>
      <div className="line">{t[`type_${job.job_type}`] ?? job.job_type}</div>
      <div className="line">{job.area} · {job.distance_km} {t.km}</div>
      {job.battery_class && <div className="line">{job.battery_class}{job.battery_weight_kg != null && ` · ${job.battery_weight_kg} ${t.kg}`}</div>}
      {job.battery_model && <div className="line">{job.battery_model}</div>}
    </>
  )
}

export default function ActiveJob({ t, token, job, notify, fail, refresh }) {
  return (
    <article className="card">
      <div className="step">{t[`step_${job.status}`]}</div>
      <div className="line muted">{job.ticket_id}</div>
      <Payout t={t} job={job} />
      <JobLines t={t} job={job} />
      {job.status === 'CLAIMED' ? <StorePickup t={t} job={job} /> : (
        <>
          <div className="line"><span className="muted">{t.customer}:</span> <strong>{job.customer_name}</strong></div>
          <a className="button" href={`tel:${job.customer_phone}`}>📞 {t.call} {job.customer_phone}</a>
          <a className="button" href={job.maps_url} target="_blank" rel="noreferrer">📍 {t.maps}</a>
        </>
      )}
      {job.status === 'PICKED_UP' && <ArrivalOtp t={t} token={token} job={job} notify={notify} fail={fail} refresh={refresh} />}
      {job.status === 'IN_PROGRESS' && <Proofs t={t} token={token} job={job} notify={notify} fail={fail} refresh={refresh} />}
    </article>
  )
}

function StorePickup({ t, job }) {
  return (
    <>
      <p className="deadline">{fill(t.reachBy, { time: job.reach_by })}</p>
      <div className="line">{job.store.name}</div>
      <div>{job.store.address}</div>
      <a className="button" href={job.store.maps_url} target="_blank" rel="noreferrer">🏬 {t.storeMaps}</a>
      <p className="muted">🔒 {t.storeHint}</p>
    </>
  )
}

function ArrivalOtp({ t, token, job, notify, fail, refresh }) {
  const [otp, setOtp] = useState('')
  const [busy, setBusy] = useState(false)
  const locked = job.otp_attempts_left === 0

  const verify = async (event) => {
    event.preventDefault()
    setBusy(true)
    try {
      await api(`/partner/jobs/${job.id}/verify-otp`, { token, method: 'POST', body: { otp } })
      notify({ key: 'otpOk' })
    } catch (e) {
      setOtp('')
      fail(e)
    }
    await refresh()
    setBusy(false)
  }

  if (locked) return <p className="error" role="alert">{t.otpLocked}</p>
  return (
    <form onSubmit={verify}>
      <label>{t.arrivalOtp}
        <input className="otp" inputMode="numeric" autoComplete="off" maxLength="4" value={otp} onChange={(e) => setOtp(e.target.value.replace(/\D/g, ''))} />
      </label>
      <div className="muted">{t.otpHint}</div>
      <button className="primary" disabled={otp.length !== 4 || busy}>{busy ? t.sending : t.verifyOtp}</button>
    </form>
  )
}

function Proofs({ t, token, job, notify, fail, refresh }) {
  const [utr, setUtr] = useState(job.payment_ref_utr ?? '')
  const [noOld, setNoOld] = useState(job.no_old_battery)
  const [reason, setReason] = useState(job.no_old_battery_reason ?? '')
  const [busy, setBusy] = useState(false)

  const oldReady = noOld ? job.no_old_battery && !!reason : job.proofs.old_battery_sn
  const done = [job.proofs.new_battery_sn, oldReady, job.proofs.vehicle_plate, job.proofs.payment_proof].filter(Boolean).length

  const saveNoOld = async (checked, why) => {
    setNoOld(checked)
    setReason(why)
    if (checked && !why) return // saved once a reason is picked
    try {
      await api(`/partner/jobs/${job.id}/no-old-battery`, { token, method: 'PUT', body: { no_old_battery: checked, reason: why || null } })
    } catch (e) {
      setNoOld(job.no_old_battery)
      fail(e)
    }
    refresh()
  }

  const submit = async () => {
    setBusy(true)
    try {
      await api(`/partner/jobs/${job.id}/submit`, { token, method: 'POST', body: { payment_ref_utr: utr } })
      notify({ key: 'doneOk' })
    } catch (e) {
      fail(e)
    }
    await refresh()
    setBusy(false)
  }

  const slot = (name, extra) => <Slot t={t} token={token} jobId={job.id} name={name} saved={job.proofs[name]} refresh={refresh} {...extra} />

  return (
    <>
      {slot('new_battery_sn')}
      {noOld ? <div className="slot"><strong>{t.proof_old_battery_sn}</strong></div> : slot('old_battery_sn')}
      <label className="check">
        <input type="checkbox" checked={noOld} onChange={(e) => saveNoOld(e.target.checked, '')} /> {t.noOldBattery}
      </label>
      {noOld && (
        <label>{t.reason}
          <select value={reason} onChange={(e) => saveNoOld(true, e.target.value)}>
            <option value="" disabled>{t.chooseReason}</option>
            {REASONS.map((r) => <option key={r} value={r}>{t[`reason_${r}`]}</option>)}
          </select>
        </label>
      )}
      {slot('vehicle_plate')}
      {slot('payment_proof', { gallery: true, fields: { payment_ref_utr: utr } })}
      <label>{t.utr}<input maxLength="40" value={utr} onChange={(e) => setUtr(e.target.value)} /></label>
      <p className="muted">{fill(t.proofCount, { done })}</p>
      <button className="primary done" disabled={done < 4 || busy} onClick={submit}>{busy ? t.sending : t.jobDone}</button>
    </>
  )
}

/** One proof photo. Uploads as soon as it is picked; a failed photo is kept for retry. */
function Slot({ t, token, jobId, name, saved, refresh, gallery, fields }) {
  const [state, setState] = useState({ busy: false, error: '', blob: null })

  const upload = async (blob) => {
    setState({ busy: true, error: '', blob })
    const form = new FormData()
    form.append('photo', blob, 'photo.jpg')
    Object.entries(fields ?? {}).forEach(([key, value]) => form.append(key, value))
    try {
      await api(`/partner/jobs/${jobId}/proofs/${name}`, { token, method: 'POST', form, timeout: 90000 })
      await refresh()
      setState({ busy: false, error: '', blob: null })
    } catch (e) {
      const error = e.status === 415 ? 'badPhoto' : e.status === 413 ? 'photoTooBig' : e.status === 409 ? 'jobChanged' : e.status === 0 ? 'network' : 'uploadFailed'
      setState({ busy: false, error, blob: e.status === 415 || e.status === 413 ? null : blob })
    }
  }

  const pick = async (event) => {
    const file = event.target.files[0]
    event.target.value = ''
    if (!file) return
    setState({ busy: true, error: '', blob: null })
    upload(await compress(file))
  }

  return (
    <div className={saved ? 'slot ready' : 'slot'}>
      <strong>{t[`proof_${name}`]}</strong>
      {saved && !state.busy && <span className="tag on">✓ {t.uploaded}</span>}
      {state.error && <p className="error" role="alert">{t[state.error]}</p>}
      {state.error && state.blob && <button onClick={() => upload(state.blob)}>↻ {t.retry}</button>}
      <label className="button">
        📷 {state.busy ? t.uploading : saved ? t.retake : gallery ? t.choosePayment : t.takePhoto}
        {/* Only the payment proof may come from the gallery: UPI confirmations are screenshots. */}
        <input type="file" accept="image/*" capture={gallery ? undefined : 'environment'} hidden disabled={state.busy} onChange={pick} />
      </label>
    </div>
  )
}
