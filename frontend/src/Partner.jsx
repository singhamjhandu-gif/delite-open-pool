import { useCallback, useEffect, useRef, useState } from 'react'
import ActiveJob, { JobLines, Payout } from './ActiveJob.jsx'
import { api } from './api.js'
import { STRINGS, fill } from './i18n.js'

const POLL_MS = 5000

const errorKey = (error) =>
  ({ 0: 'network', 401: 'badLogin', 403: 'inactive', 404: 'taken', 409: 'jobChanged', 429: 'locked' })[error.status] ?? 'error'

/** A notice is kept as data so it follows the language toggle. */
function noticeText(t, lang, notice) {
  const detail = notice.error?.detail
  if (detail?.[lang]) return detail[lang]
  if (detail?.code === 'WRONG_OTP') return fill(t.wrongOtp, { left: detail.attempts_left })
  if (detail?.code === 'PROOFS_MISSING') return t.proofsMissing
  if (notice.error?.status === 429 && typeof detail === 'string' && detail.startsWith('OTP')) return t.otpLocked
  return t[notice.key ?? errorKey(notice.error)]
}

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
    ? <Home t={t} lang={lang} token={token} saveToken={saveToken} langButton={langButton} />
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

function Home({ t, lang, token, saveToken, langButton }) {
  // Remembered so a low-memory reload after using the camera returns to the same tab.
  const [tab, setTab] = useState(sessionStorage.getItem('tab') || 'open')
  const [online, setOnline] = useState(false)
  const [open, setOpen] = useState([])
  const [gate, setGate] = useState({ blocked: null, peak: false, unreturned: [] })
  const [active, setActive] = useState([])
  const [returns, setReturns] = useState([])
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState(null)
  const [offlineError, setOfflineError] = useState(false)
  const statuses = useRef({})

  const showTab = useCallback((name) => {
    sessionStorage.setItem('tab', name)
    setTab(name)
  }, [])

  const fail = useCallback((e) => {
    // An expired session or a deactivated account returns to login.
    if (e.status === 401 || e.status === 403) saveToken(null)
    else setNotice({ error: e })
  }, [saveToken])

  const refresh = useCallback(async () => {
    try {
      const [openResult, activeResult] = await Promise.all([
        api('/partner/jobs/open', { token }),
        api('/partner/jobs/active', { token }),
      ])
      setOnline(openResult.online)
      setOpen(openResult.jobs)
      if (openResult.claim_gate) setGate(openResult.claim_gate)
      setActive(activeResult.jobs)
      setReturns(activeResult.awaiting_return)
      setOfflineError(false)
      if (activeResult.jobs.some((j) => j.status === 'PICKED_UP' && statuses.current[j.id] === 'CLAIMED')) setNotice({ key: 'pickedOk' })
      statuses.current = Object.fromEntries(activeResult.jobs.map((j) => [j.id, j.status]))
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
    setNotice(null)
    try {
      await api(`/partner/jobs/${id}/claim`, { token, method: 'POST' })
      showTab('active')
    } catch (e) {
      fail(e)
    }
    await refresh()
    setBusy('')
  }

  const tickets = gate.unreturned.map((job) => job.ticket_id).join(', ')
  const banner = gate.blocked === 'RETURN_REQUIRED' ? fill(t.returnToUnlock, { ticket: tickets })
    : gate.blocked === 'PEAK_LIMIT' ? t.peakLimit
    : gate.blocked === 'ACTIVE_CAP' ? t.activeCap
    : gate.peak && gate.unreturned.length ? t.peakOpen : ''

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
        <button className={tab === 'open' ? 'selected' : ''} onClick={() => showTab('open')}>{t.openJobs} ({open.length})</button>
        <button className={tab === 'active' ? 'selected' : ''} onClick={() => showTab('active')}>{t.activeJob} ({active.length})</button>
      </nav>
      <main>
        {offlineError && <p className="error" role="alert">{t.network}</p>}
        {notice && <p className="notice" role="status" onClick={() => setNotice(null)}>{noticeText(t, lang, notice)}</p>}
        {tab === 'open' && (
          <>
            {online && banner && <p className="notice" role="status">{banner}</p>}
            {open.length === 0 ? <p className="empty">{online ? t.noJobs : t.goOnline}</p> : open.map((job) => (
              <article className="card" key={job.id}>
                <Payout t={t} job={job} />
                <JobLines t={t} job={job} />
                <button className="primary" disabled={busy !== '' || !!gate.blocked} onClick={() => claim(job.id)}>
                  {busy === job.id ? t.claiming : t.claim}
                </button>
              </article>
            ))}
          </>
        )}
        {/* Hidden rather than removed, so a failed photo survives switching tabs. */}
        <div hidden={tab !== 'active'}>
          {active.length === 0 && returns.length === 0 && <p className="empty">{t.noActive}</p>}
          {active.map((job) => (
            <ActiveJob key={job.id} t={t} token={token} job={job} notify={setNotice} fail={fail} refresh={refresh} />
          ))}
          {returns.map((job) => (
            <article className="card" key={job.id}>
              <div className="step">{t.awaitingReturn}</div>
              <div className="line">{job.ticket_id}</div>
              {job.needs_scrap && <div>• {t.needScrap}</div>}
              {job.needs_kit && <div>• {t.needKit}</div>}
            </article>
          ))}
        </div>
        <button className="link" onClick={() => saveToken(null)}>{t.logout}</button>
      </main>
    </>
  )
}
