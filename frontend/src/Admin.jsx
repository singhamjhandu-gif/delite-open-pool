import { useCallback, useEffect, useState } from 'react'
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
  const [rules, setRules] = useState(null)
  const [message, setMessage] = useState('')

  const call = useCallback(async (path, options) => {
    try {
      return await api(`/admin${path}`, { ...options, token })
    } catch (e) {
      if (e.status === 401 || e.status === 403) logout()
      setMessage(e.message)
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
    call('/fees').then((result) => result && setRules(result.rules))
  }, [load, call])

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
      {message && <p className="notice" role="status" onClick={() => setMessage('')}>{message}</p>}
      {metrics && (
        <section className="card">
          <h2>Loop 1 metrics</h2>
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
      <section className="card">
        <h2>Partners</h2>
        <button onClick={sync}>Sync Fleet Directory</button>
        {partners.map((p) => <PartnerRow key={p.id + JSON.stringify(p.stations)} partner={p} call={call} reload={load} setMessage={setMessage} />)}
      </section>
      {rules && <Fees rules={rules} call={call} setRules={setRules} setMessage={setMessage} />}
    </>
  )
}

function PartnerRow({ partner, call, reload, setMessage }) {
  const [rows, setRows] = useState(Object.entries(partner.stations))
  const [pin, setPin] = useState('')
  const patch = async (body, ok) => {
    if (await call(`/partners/${partner.id}`, { method: 'PATCH', body })) {
      setMessage(ok)
      reload()
    }
  }
  const edit = (index, column, value) => setRows(rows.map((row, i) => (i === index ? row.map((v, c) => (c === column ? value : v)) : row)))
  const save = () => {
    const stations = Object.fromEntries(rows.filter(([s, n]) => s.trim() || n.trim()))
    patch({ stations, ...(pin && { pin }) }, `Saved ${partner.name}`)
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
      <label>{partner.has_pin ? 'Reset PIN (optional)' : 'Set PIN (needed to log in)'}
        <input inputMode="numeric" maxLength="6" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))} />
      </label>
      <button className="primary" disabled={pin !== '' && pin.length < 4} onClick={save}>Save</button>
    </details>
  )
}

function Fees({ rules, call, setRules, setMessage }) {
  const update = (vehicle, rule) => setRules({ ...rules, [vehicle]: rule })
  const save = async () => {
    if (await call('/fees', { method: 'PUT', body: { rules } })) setMessage('Fee rules saved')
  }
  return (
    <section className="card">
      <h2>Fee rules</h2>
      {Object.entries(rules).map(([vehicle, rule]) => (
        <div key={vehicle}>
          <h3>{vehicle}</h3>
          <label>Base fee ₹<input type="number" min="0" value={rule.base_fee} onChange={(e) => update(vehicle, { ...rule, base_fee: Number(e.target.value) })} /></label>
          {rule.bands.map((band, i) => {
            const set = (key, value) => update(vehicle, { ...rule, bands: rule.bands.map((b, j) => (i === j ? { ...b, [key]: Number(value) } : b)) })
            return (
              <div className="pair" key={i}>
                <label>Up to km<input type="number" min="0" value={band.up_to_km} onChange={(e) => set('up_to_km', e.target.value)} /></label>
                <label>Extra ₹<input type="number" min="0" value={band.extra} onChange={(e) => set('extra', e.target.value)} /></label>
              </div>
            )
          })}
        </div>
      ))}
      <p className="muted">Jobs beyond the last band pay the last band's extra.</p>
      <button className="primary" onClick={save}>Save fee rules</button>
    </section>
  )
}
