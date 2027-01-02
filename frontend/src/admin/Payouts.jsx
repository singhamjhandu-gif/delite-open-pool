import { useCallback, useEffect, useState } from 'react'

const LABELS = { base_inr: 'Base', extra_km_inr: 'Distance', surge_inr: 'Surge', manual_boost_inr: 'Boost', sla_bonus_inr: 'On-time', admin_adjustment_inr: 'Adjustment' }

export default function Payouts({ call }) {
  const [data, setData] = useState(null)
  const [showPaid, setShowPaid] = useState(false)

  const load = useCallback(async () => {
    const result = await call(`/payouts?include_paid=${showPaid}`)
    if (result) setData(result)
  }, [call, showPaid])

  useEffect(() => { load() }, [load])

  const exportJson = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
    const link = Object.assign(document.createElement('a'), { href: url, download: `payouts-${data.generated_at.slice(0, 10)}.json` })
    link.click()
    URL.revokeObjectURL(url)
  }

  const mark = async (row) => {
    await call(`/jobs/${row.job_id}/paid-out`, { method: 'POST', body: { paid_out: !row.paid_out } })
    load()
  }

  if (!data) return null
  return (
    <section className="card">
      <h2>Payout queue · ₹{data.total_inr}</h2>
      <p className="muted">Settle by UPI at 11:00 AM the day after clearance.</p>
      <label className="check"><input type="checkbox" checked={showPaid} onChange={(e) => setShowPaid(e.target.checked)} /> Show paid</label>
      <button onClick={load}>Refresh</button>
      <button onClick={exportJson} disabled={!data.payouts.length}>Export JSON</button>
      {data.payouts.length === 0 && <p className="empty">Nothing to pay</p>}
      {data.payouts.map((row) => (
        <div className="slot" key={row.job_id}>
          <div className="line">₹{row.final_payable_inr} → {row.tech_name}</div>
          <div>UPI: {row.upi_id || <span className="error">not set</span>}</div>
          <div className="muted">{row.ticket_id} · {row.job_id} · due {new Date(row.settlement_due).toLocaleDateString('en-IN')}</div>
          <div className="muted">
            {Object.entries(LABELS).filter(([key]) => row.items[key]).map(([key, label]) => `${label} ₹${row.items[key]}`).join(' + ')}
            {row.adjustment_reason && ` (${row.adjustment_reason})`}
          </div>
          <button onClick={() => mark(row)}>{row.paid_out ? 'Paid ✓ (undo)' : 'Mark paid out'}</button>
        </div>
      ))}
    </section>
  )
}
