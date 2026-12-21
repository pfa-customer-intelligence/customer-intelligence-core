import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { createCampaign, fetchCampaigns } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, scopedSources, formatDate } from '../components/DataDisplay'
import { amount, errorMessage } from '../components/ProposalDisplay'

const SEGMENTS = ['high_risk_high_value', 'high_risk_low_value', 'low_risk_high_value', 'low_risk_low_value', 'unscored']

export default function Campaigns() {
  const { profile } = useAuth()
  const allowed = useMemo(() => scopedSources(profile).filter(source => ['telco', 'kkbox'].includes(source)), [profile])
  const [campaigns, setCampaigns] = useState(null)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState('')
  const [source, setSource] = useState(allowed[0] || 'telco')
  const [segment, setSegment] = useState('high_risk_high_value')
  const [budget, setBudget] = useState('')
  const [startsAt, setStartsAt] = useState('')
  const [endsAt, setEndsAt] = useState('')
  const [owner, setOwner] = useState('')
  const [offers, setOffers] = useState([])

  function refresh() {
    const controller = new AbortController()
    setError(null)
    fetchCampaigns({ page_size: 100 }, controller.signal)
      .then(data => setCampaigns(data))
      .catch(err => setError(errorMessage(err)))
    return () => controller.abort()
  }

  useEffect(refresh, [])

  async function create(e) {
    e.preventDefault()
    setBusy(true); setError(null); setNotice(null)
    try {
      await createCampaign({ name, source, segment, budget_amount: Number(budget),
        starts_at: startsAt ? new Date(startsAt).toISOString() : null,
        ends_at: endsAt ? new Date(endsAt).toISOString() : null, owner: owner || null, offers })
      setNotice(`Campagne « ${name} » créée.`)
      setName(''); setBudget('')
      refresh()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return <div className="page">
    <h1>Campagnes</h1>
    <p className="muted">Ciblage par source et segment T15, plafond de campagne et suivi des propositions. Les résultats restent simulés et les décisions relèvent du manager.</p>

    <section className="panel detail-section">
      <h2>Créer une campagne</h2>
      <form className="filters" onSubmit={create}>
        <label>Nom<input value={name} onChange={e => setName(e.target.value)} required maxLength={200} /></label>
        <label>Source
          <select value={source} onChange={e => setSource(e.target.value)}>
            {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
          </select>
        </label>
        <label>Segment
          <select value={segment} onChange={e => setSegment(e.target.value)}>
            {SEGMENTS.map(value => <option key={value} value={value}>{value}</option>)}
          </select>
        </label>
        <label>Début<input type="datetime-local" value={startsAt} onChange={e => setStartsAt(e.target.value)} /></label>
        <label>Fin<input type="datetime-local" value={endsAt} onChange={e => setEndsAt(e.target.value)} /></label>
        <label>Responsable<input value={owner} onChange={e => setOwner(e.target.value)} maxLength={200} /></label>
        <label>Offres admises, identifiants séparés par des virgules
          <input value={offers.join(', ')} onChange={e => setOffers(e.target.value.split(',').map(v => v.trim()).filter(Boolean))} />
        </label>
        <label>Budget (unité de la source)
          <input type="number" min="0" step="0.01" value={budget} onChange={e => setBudget(e.target.value)} required />
        </label>
        <button className="btn-primary" type="submit" disabled={busy || !name || budget === ''}>Créer</button>
      </form>
    </section>

    {error && <div role="alert" className="alert error">{error}</div>}
    {notice && <div role="status" className="alert success">{notice}</div>}
    {!campaigns && !error && <p role="status">Chargement des campagnes…</p>}
    {campaigns && <div className="panel">
      <div className="panel-heading"><h2>Campagnes</h2><span>{campaigns.meta.total.toLocaleString('fr-FR')} campagne(s)</span></div>
      {campaigns.items.length === 0 ? <p className="muted">Aucune campagne.</p> : <div className="table-wrap">
        <table className="data-table">
          <thead><tr><th>Nom</th><th>Source</th><th>Segment</th><th>Budget</th><th>Engagé</th><th>Propositions</th><th>Statut</th><th>Créée le</th></tr></thead>
          <tbody>{campaigns.items.map(campaign => <tr key={campaign.campaign_id}>
            <td><Link className="data-link" to={`/campaigns/${encodeURIComponent(campaign.campaign_id)}`}>{campaign.name}</Link></td>
            <td>{SOURCES[campaign.source]}</td>
            <td>{campaign.segment}</td>
            <td>{amount(campaign.budget_amount, campaign.amount_unit)}</td>
            <td>{amount(campaign.metrics.engaged, campaign.amount_unit)}</td>
            <td>{campaign.metrics.proposals} ({campaign.metrics.approved} approuvée(s))</td>
            <td>{campaign.status}</td>
            <td>{formatDate(campaign.created_at)}</td>
          </tr>)}</tbody>
        </table>
      </div>}
    </div>}
  </div>
}
