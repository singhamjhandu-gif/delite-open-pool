import { useCallback, useEffect, useState } from 'react'
import Jobs from './admin/Jobs.jsx'
import Payouts from './admin/Payouts.jsx'
import RateCard from './admin/RateCard.jsx'
import { api } from './api.js'

export default function Admin() {
  // sessionStorage: the admin session ends when the tab closes.
  const [token, setToken] = useState(sessionStorage.getItem('adminToken'))
  const save = useCallback((value) => {
    if (value) sessionStorage.setItem('adminToken', value)
    else sessionStorage.removeItem('adminToken')
    setToken(value)
  }, [])
  return (
    <>
      <header>
        <h1>Delite Admin</h1>
        {token && <button className="chip" onClick={() => save(null)}>Log out</button>}
      </header>
      <main>{token ? <Dashboard token={token} logout={() => save(null)} /> : <AdminLogin save={save} />}</main>
    </>
  )
}

function AdminLogin({ save }) {
  const [form, setForm] = useState({ username: '', password: '' })
  const [error, setError] = useState('')
  const submit = async (event) => {
    event.preventDefault()
    try {
      save((await api('/admin/login', { method: 'POST', body: form })).token)
    } catch (e) {
      setError(e.message)
    }
  }
  return (
    <form className="card" onSubmit={submit}>
      <label>Username<input autoComplete="username" autoCapitalize="none" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></label>
      <label>Password<input type="password" autoComplete="current-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary">Log in</button>
    </form>
  )
}

function Dashboard({ token, logout }) {
  const [metrics, setMetrics] = useState(null)
  const [partners, setPartners] = useState([])
  const [tab, setTab] = useState('jobs')
  const [message, setMessage] = useState('')

  const call = useCallback(async (path, options) => {
    try {
      return await api(`/admin${path}`, { ...options, token })
    } catch (e) {
      if (e.status === 401 || e.status === 403) logout()
      setMessage(e.status === 422 ? 'Check the form: a field is missing or invalid.' : e.message)
      return null
    }
  }, [token, logout])

  const load = useCallback(async () => {
    const [m, p] = await Promise.all([call('/metrics'), call('/partners')])
    if (m) setMetrics(m)
    if (p) setPartners(p.partners)
  }, [call])

  useEffect(() => {
    load()
  }, [load, tab])

  const sync = async () => {
    const r = await call('/fleet/sync', { method: 'POST' })
    if (!r) return
    setMessage(r.mode === 'mock'
      ? `Mock mode: no sheet bridge configured. ${r.total} partner records on file.`
      : `Synced: ${r.added} added, ${r.updated} updated, ${r.skipped} skipped.`)
    load()
  }

  const show = (value, unit) => (value == null ? '—' : `${value}${unit}`)

  return (
    <>
      <div className="tabs">
        {[['jobs', 'Jobs'], ['payouts', 'Payouts'], ['rates', 'Rate card'], ['partners', 'Partners'], ['metrics', 'Metrics']].map(([id, label]) => (
          <button key={id} className={tab === id ? 'selected' : ''} onClick={() => setTab(id)}>{label}</button>
        ))}
      </div>
      {message && <p className="notice" role="status" onClick={() => setMessage('')}>{message}</p>}
      {tab === 'jobs' && <Jobs call={call} token={token} setMessage={setMessage} />}
      {tab === 'payouts' && <Payouts call={call} />}
      {tab === 'rates' && <RateCard call={call} setMessage={setMessage} />}
      {tab === 'metrics' && metrics && (
        <section className="card">
          <h2>Dispatch metrics</h2>
          <dl>
            <dt>Time-to-Claim (median)</dt><dd>{show(metrics.time_to_claim_median_s, ' s')}</dd>
            <dt>Manual Fallback Rate</dt><dd>{show(metrics.manual_fallback_rate_pct, '%')}</dd>
            <dt>Repeat Claim Rate</dt><dd>{show(metrics.repeat_claim_rate_pct, '%')}</dd>
            <dt>Clean Sync Rate</dt><dd>{show(metrics.clean_sync_rate_pct, '%')}</dd>
          </dl>
          <p className="muted">{metrics.jobs_total} jobs · {metrics.claims_total} claims</p>
          {metrics.unsynced.length > 0 && (
            <div className="error">
              Not written to the sheet. Fill these in by hand:
              {metrics.unsynced.map((u) => <div key={u.job_ref}>{u.job_ref}: {u.ticket_id} → {u.sheet_name}</div>)}
            </div>
          )}
          <button onClick={load}>Refresh</button>
        </section>
      )}
      {tab === 'partners' && (
        <section className="card">
          <h2>Partners</h2>
          <button onClick={sync}>Sync Fleet Directory</button>
          <NewRider call={call} reload={load} setMessage={setMessage} />
          {partners.map((p) => <PartnerRow key={p.id + JSON.stringify(p.stations)} partner={p} call={call} reload={load} setMessage={setMessage} />)}
        </section>
      )}
    </>
  )
}

function PartnerRow({ partner, call, reload, setMessage }) {
  const [rows, setRows] = useState(Object.entries(partner.stations))
  const [pin, setPin] = useState('')
  const [upi, setUpi] = useState(partner.upi_id)
  const patch = async (body, ok) => {
    if (await call(`/partners/${partner.id}`, { method: 'PATCH', body })) {
      setMessage(ok)
      reload()
    }
  }
  const edit = (index, column, value) => setRows(rows.map((row, i) => (i === index ? row.map((v, c) => (c === column ? value : v)) : row)))
  const save = () => {
    const stations = Object.fromEntries(rows.filter(([s, n]) => s.trim() || n.trim()))
    patch({ stations, upi_id: upi.trim(), ...(pin && { pin }) }, `Saved ${partner.name}`)
    setPin('')
  }
  return (
    <details>
      <summary>
        <strong>{partner.name}</strong> ···{partner.mobile_last4}
        <span className={partner.active ? 'tag on' : 'tag'}>{partner.active ? 'Active' : 'Inactive'}</span>
      </summary>
      <button onClick={() => patch({ active: !partner.active }, `${partner.name} ${partner.active ? 'deactivated' : 'activated'}`)}>
        {partner.active ? 'Deactivate' : 'Activate'}
      </button>
      <p className="muted">Station → exact Google Sheet dropdown name</p>
      {rows.map(([station, name], i) => (
        <div className="pair" key={i}>
          <input aria-label="Station code" placeholder="HUB-BZA" value={station} onChange={(e) => edit(i, 0, e.target.value)} />
          <input aria-label="Dropdown name" placeholder="Sheet name" value={name} onChange={(e) => edit(i, 1, e.target.value)} />
          <button aria-label="Remove station" onClick={() => setRows(rows.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button onClick={() => setRows([...rows, ['', '']])}>Add station</button>
      <label>UPI ID for settlement<input autoCapitalize="none" value={upi} onChange={(e) => setUpi(e.target.value)} /></label>
      <label>{partner.has_pin ? 'Reset PIN (optional)' : 'Set PIN (needed to log in)'}
        <input inputMode="numeric" maxLength="6" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))} />
      </label>
      <button className="primary" disabled={pin !== '' && pin.length < 4} onClick={save}>Save</button>
    </details>
  )
}

function NewRider({ call, reload, setMessage }) {
  const [form, setForm] = useState({ name: '', mobile: '' })
  const add = async (event) => {
    event.preventDefault()
    if (await call('/partners', { method: 'POST', body: form })) {
      setMessage(`${form.name} added as inactive. Set stations and PIN, then activate after the trial swap.`)
      setForm({ name: '', mobile: '' })
      reload()
    }
  }
  return (
    <details>
      <summary>Add a new rider</summary>
      <form onSubmit={add}>
        <label>Name<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
        <label>Mobile<input inputMode="numeric" maxLength="10" value={form.mobile} onChange={(e) => setForm({ ...form, mobile: e.target.value.replace(/\D/g, '') })} /></label>
        <button className="primary" disabled={!form.name || form.mobile.length !== 10}>Add rider</button>
      </form>
    </details>
  )
}
