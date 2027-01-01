import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import { STRINGS } from './i18n.js'

const POLL_MS = 5000

const errorKey = (error) =>
  ({ 0: 'network', 401: 'badLogin', 403: 'inactive', 404: 'taken', 409: 'taken', 429: 'locked' })[error.status] ?? 'error'

export default function Partner() {
  const [lang, setLang] = useState(localStorage.getItem('lang') || 'en')
  const [token, setToken] = useState(localStorage.getItem('partnerToken'))
  const t = STRINGS[lang]

  const toggleLang = () => {
    const next = lang === 'en' ? 'te' : 'en'
    localStorage.setItem('lang', next)
    document.documentElement.lang = next
    setLang(next)
  }
  const saveToken = useCallback((value) => {
    if (value) localStorage.setItem('partnerToken', value)
    else localStorage.removeItem('partnerToken')
    setToken(value)
  }, [])

  const langButton = <button className="chip" onClick={toggleLang}>{lang === 'en' ? 'తెలుగు' : 'English'}</button>
  return token
    ? <Home t={t} token={token} saveToken={saveToken} langButton={langButton} />
    : <Login t={t} saveToken={saveToken} langButton={langButton} />
}

function Login({ t, saveToken, langButton }) {
  const [mobile, setMobile] = useState('')
  const [pin, setPin] = useState('')
  const [error, setError] = useState('')

  const submit = async (event) => {
    event.preventDefault()
    setError('')
    try {
      const result = await api('/partner/login', { method: 'POST', body: { mobile, pin } })
      saveToken(result.token)
    } catch (e) {
      setError(errorKey(e))
    }
  }

  return (
    <>
      <header><h1>{t.brand}</h1>{langButton}</header>
      <main>
        <form className="card" onSubmit={submit}>
          <label>{t.mobile}
            <input type="tel" inputMode="numeric" autoComplete="username" maxLength="10" value={mobile}
              onChange={(e) => setMobile(e.target.value.replace(/\D/g, ''))} />
          </label>
          <label>{t.pin}
            <input type="password" inputMode="numeric" autoComplete="current-password" maxLength="6" value={pin}
              onChange={(e) => setPin(e.target.value.replace(/\D/g, ''))} />
          </label>
          {error && <p className="error" role="alert">{t[error]}</p>}
          <button className="primary" disabled={mobile.length !== 10 || pin.length < 4}>{t.login}</button>
        </form>
      </main>
    </>
  )
}

function Home({ t, token, saveToken, langButton }) {
  const [tab, setTab] = useState('open')
  const [online, setOnline] = useState(false)
  const [open, setOpen] = useState([])
  const [active, setActive] = useState([])
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [offlineError, setOfflineError] = useState(false)

  const fail = useCallback((e) => {
    // An expired session or a deactivated account returns to login.
    if (e.status === 401 || e.status === 403) saveToken(null)
    else setNotice(errorKey(e))
  }, [saveToken])

  const refresh = useCallback(async () => {
    try {
      const [openResult, activeResult] = await Promise.all([
        api('/partner/jobs/open', { token }),
        api('/partner/jobs/active', { token }),
      ])
      setOnline(openResult.online)
      setOpen(openResult.jobs)
      setActive(activeResult.jobs)
      setOfflineError(false)
    } catch (e) {
      if (e.status === 401 || e.status === 403) saveToken(null)
      else setOfflineError(true)
    }
  }, [token, saveToken])

  useEffect(() => {
    refresh()
    const timer = setInterval(refresh, POLL_MS)
    return () => clearInterval(timer)
  }, [refresh])

  const toggleOnline = async () => {
    try {
      const result = await api('/partner/availability', { token, method: 'PUT', body: { online: !online } })
      setOnline(result.online)
      refresh()
    } catch (e) {
      fail(e)
    }
  }

  const claim = async (id) => {
    setBusy(id)
    setNotice('')
    try {
      const job = await api(`/partner/jobs/${id}/claim`, { token, method: 'POST' })
      setActive((jobs) => [...jobs.filter((j) => j.id !== id), job])
      setTab('active')
    } catch (e) {
      fail(e)
    }
    setBusy('')
    refresh()
  }

  return (
    <>
      <header>
        <h1>{t.brand}</h1>
        {langButton}
        <button className={online ? 'toggle on' : 'toggle'} role="switch" aria-checked={online} onClick={toggleOnline}>
          ● {online ? t.online : t.offline}
        </button>
      </header>
      <nav>
        <button className={tab === 'open' ? 'selected' : ''} onClick={() => setTab('open')}>{t.openJobs} ({open.length})</button>
        <button className={tab === 'active' ? 'selected' : ''} onClick={() => setTab('active')}>{t.activeJob} ({active.length})</button>
      </nav>
      <main>
        {offlineError && <p className="error" role="alert">{t.network}</p>}
        {notice && <p className="notice" role="status" onClick={() => setNotice('')}>{t[notice]}</p>}
        {tab === 'open' && (open.length === 0
          ? <p className="empty">{online ? t.noJobs : t.goOnline}</p>
          : open.map((job) => (
            <article className="card" key={job.id}>
              <div className="payout">₹{job.payout}</div>
              <div className="line">{job.area} · {job.distance_km} {t.km}</div>
              <div className="line">{job.battery_class}{job.battery_weight_kg != null && ` · ${job.battery_weight_kg} ${t.kg}`}</div>
              <div className="line">{job.battery_model}</div>
              <button className="primary" disabled={busy !== ''} onClick={() => claim(job.id)}>
                {busy === job.id ? t.claiming : t.claim}
              </button>
            </article>
          )))}
        {tab === 'active' && (active.length === 0
          ? <p className="empty">{t.noActive}</p>
          : active.map((job) => (
            <ActiveJob key={job.id} t={t} token={token} job={job} fail={fail}
              onDone={() => { setNotice('doneOk'); refresh() }} />
          )))}
        <button className="link" onClick={() => saveToken(null)}>{t.logout}</button>
      </main>
    </>
  )
}

function ActiveJob({ t, token, job, fail, onDone }) {
  const [photo, setPhoto] = useState(null)
  const [busy, setBusy] = useState(false)

  const done = async () => {
    setBusy(true)
    const form = new FormData()
    form.append('photo', photo)
    try {
      await api(`/partner/jobs/${job.id}/complete`, { token, method: 'POST', form })
      onDone()
    } catch (e) {
      fail(e)
    }
    setBusy(false)
  }

  return (
    <article className="card">
      <div className="payout">₹{job.payout}</div>
      <div className="line muted">{job.ticket_id} · {job.area} · {job.distance_km} {t.km}</div>
      <div className="line">{job.battery_class} · {job.battery_model}</div>
      <div className="line"><span className="muted">{t.customer}:</span> <strong>{job.customer_name}</strong></div>
      <a className="button" href={`tel:${job.customer_phone}`}>📞 {t.call} {job.customer_phone}</a>
      <a className="button" href={job.maps_url} target="_blank" rel="noreferrer">📍 {t.maps}</a>
      <label className="button">
        📷 {photo ? t.photoReady : t.addPhoto}
        <input type="file" accept="image/*" capture="environment" hidden onChange={(e) => setPhoto(e.target.files[0] ?? null)} />
      </label>
      <button className="primary done" disabled={!photo || busy} onClick={done}>{busy ? t.sending : t.jobDone}</button>
    </article>
  )
}
