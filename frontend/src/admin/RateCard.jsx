import { useCallback, useEffect, useState } from 'react'

const label = (key) => key.replaceAll('_', ' ').replace(' inr', ' ₹')

export default function RateCard({ call, setMessage }) {
  const [card, setCard] = useState(null)

  const load = useCallback(async () => {
    const result = await call('/rate-card')
    if (result) setCard(result)
  }, [call])

  useEffect(() => { load() }, [load])

  if (!card) return null

  const toggle = async (body, ok) => {
    if (await call('/rate-card/toggles', { method: 'POST', body })) setMessage(ok)
    load()
  }
  const publish = async () => {
    const { global_rules, job_types, surges, bonuses, version } = card
    const saved = await call('/rate-card', { method: 'PUT', body: { base_version: version, global_rules, job_types, surges, bonuses } })
    if (saved) setMessage(`Published ${saved.version}`)
    load()
  }
  // Fields that are fixed choices or controlled by the buttons above are not editable here.
  const fields = (values, onChange, skip = []) => Object.entries(values).filter(([key]) => !skip.includes(key)).map(([key, value]) => (
    typeof value === 'boolean'
      ? <label className="check" key={key}><input type="checkbox" checked={value} onChange={(e) => onChange({ ...values, [key]: e.target.checked })} /> {label(key)}</label>
      : (
        <label key={key}>{label(key)}
          <input type={typeof value === 'number' ? 'number' : 'text'} value={value}
            onChange={(e) => onChange({ ...values, [key]: typeof value === 'number' ? Number(e.target.value) : e.target.value })} />
        </label>
      )
  ))
  const set = (section) => (values) => setCard({ ...card, [section]: values })
  const rules = card.global_rules

  return (
    <>
      <section className="card">
        <h2>Live switches</h2>
        <button onClick={() => toggle({ rain_mode_on: !card.surges.rain_mode_on }, 'Rain mode updated')}>
          Rain surge: {card.surges.rain_mode_on ? 'ON — turn off' : 'off — turn on'}
        </button>
        <p className="line">Peak mode: {card.peak_active ? `ON until ${new Date(rules.allow_claim_before_return_expires_at).toLocaleTimeString('en-IN')}` : 'off'}</p>
        <div className="pair">
          {[60, 120, 180].map((n) => <button key={n} onClick={() => toggle({ peak_mode_minutes: n }, `Peak mode on for ${n} minutes`)}>{n} min</button>)}
        </div>
        <button disabled={!card.peak_active} onClick={() => toggle({ peak_mode_minutes: 0 }, 'Peak mode off')}>End peak mode</button>
      </section>
      <section className="card">
        <h2>Rate card {card.version}</h2>
        <p className="muted">Publishing creates a new version. Jobs already created keep their amounts.</p>
        {Object.entries(card.job_types).map(([type, rule]) => (
          <details key={type}>
            <summary><strong>{type}</strong> base ₹{rule.base_inr}</summary>
            {fields(rule, (next) => set('job_types')({ ...card.job_types, [type]: next }))}
          </details>
        ))}
        <details>
          <summary><strong>Dispatch rules</strong></summary>
          {fields(rules, set('global_rules'), ['distance_rounding', 'distance_basis', 'sla_clock_start', 'allow_claim_before_return', 'allow_claim_before_return_expires_at'])}
          <label>SLA clock starts at
            <select value={rules.sla_clock_start} onChange={(e) => set('global_rules')({ ...rules, sla_clock_start: e.target.value })}>
              <option value="claimed_at">Claim</option>
              <option value="picked_up_at">Store pickup</option>
            </select>
          </label>
        </details>
        <details>
          <summary><strong>Surges (IST)</strong></summary>
          {fields(card.surges, set('surges'), ['rain_mode_on'])}
        </details>
        <details>
          <summary><strong>Bonuses</strong></summary>
          <p className="muted">Reference amounts. Pay them as an adjustment on the job.</p>
          {fields(card.bonuses, set('bonuses'))}
        </details>
        <button className="primary" onClick={publish}>Publish new version</button>
      </section>
    </>
  )
}
