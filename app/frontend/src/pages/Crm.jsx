import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { fetchTickets } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, scopedSources, formatDate } from '../components/DataDisplay'
import { Code, Ident, PRIORITY_LABELS, SimulatedBadge, TICKET_STATUS, errorMessage, label } from '../components/ProposalDisplay'

export default function Crm() {
  const { profile } = useAuth()
  const allowed = useMemo(() => scopedSources(profile), [profile])
  const [params, setParams] = useSearchParams()
  const [source, setSource] = useState(params.get('source') || '')
  const [owner, setOwner] = useState(params.get('owner') || '')
  const [status, setStatus] = useState(params.get('status') || '')
  const [late, setLate] = useState(params.get('late') === 'true')
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const page = Math.max(1, Number(params.get('page')) || 1)
  const current = params.toString()

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    setResult(null)
    fetchTickets({ source: source || undefined, owner: owner || undefined, status: status || undefined,
      late: late || undefined, page, page_size: 25 }, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult(data) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [current, page, source, owner, status, late])

  function apply(e) {
    e.preventDefault()
    setParams({ ...(source && { source }), ...(owner && { owner }), ...(status && { status }),
      ...(late && { late: 'true' }), page: '1' })
  }

  function navigatePage(next) {
    const updated = new URLSearchParams(params)
    updated.set('page', String(next))
    setParams(updated)
  }

  return <div className="page">
    <h1>Suivi CRM</h1>
    <p className="muted">Tickets créés après approbation manager. Les résultats enregistrés sont simulés : aucun contact client réel n’est effectué.</p>

    <form className="filters" onSubmit={apply}>
      <label>Source
        <select value={source} onChange={e => setSource(e.target.value)}>
          <option value="">Toutes (selon scopes)</option>
          {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
        </select>
      </label>
      <label>Responsable
        <input value={owner} onChange={e => setOwner(e.target.value)} placeholder="Tous" />
      </label>
      <label>Statut
        <select value={status} onChange={e => setStatus(e.target.value)}>
          <option value="">Tous</option>
          {Object.entries(TICKET_STATUS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </select>
      </label>
      <label className="checkbox-label">
        <input type="checkbox" checked={late} onChange={e => setLate(e.target.checked)} />
        En retard uniquement
      </label>
      <button className="btn-primary" type="submit" disabled={loading}>Filtrer</button>
    </form>

    {error && <div role="alert" className="alert error">{error}</div>}
    {loading && <p role="status">Chargement des tickets…</p>}
    {result && <div className="panel">
      <div className="panel-heading"><h2>Tickets</h2><span>{result.meta.total.toLocaleString('fr-FR')} ticket(s)</span></div>
      {result.items.length === 0 ? <p className="muted">Aucun ticket pour ces filtres.</p> : <div className="table-wrap">
        <table className="data-table">
          <thead><tr><th>Ticket</th><th>Client</th><th>Source</th><th>Offre</th><th>Responsable</th><th>Échéance</th><th>Priorité</th><th>Statut</th><th>Données</th></tr></thead>
          <tbody>{result.items.map(ticket => <tr key={ticket.ticket_id}>
            <td><Link className="data-link" to={`/crm/tickets/${encodeURIComponent(ticket.ticket_id)}`}><Code value={ticket.ticket_id.slice(0, 8)} /></Link></td>
            <td><Ident value={ticket.customer} /></td>
            <td>{SOURCES[ticket.source]}</td>
            <td>{ticket.offer_label}</td>
            <td>{ticket.owner}</td>
            <td>{formatDate(ticket.due_at)}{ticket.late && <small className="cell-note">En retard</small>}</td>
            <td>{label(PRIORITY_LABELS, ticket.priority)}</td>
            <td>{label(TICKET_STATUS, ticket.status)}</td>
            <td><SimulatedBadge simulated={ticket.is_simulated} /></td>
          </tr>)}</tbody>
        </table>
      </div>}
      <div className="pagination">
        <button className="btn-secondary" disabled={page <= 1 || loading} onClick={() => navigatePage(page - 1)}>Précédent</button>
        <span>Page {page} / {Math.max(1, Math.ceil(result.meta.total / result.meta.page_size))}</span>
        <button className="btn-secondary" disabled={page * result.meta.page_size >= result.meta.total || loading} onClick={() => navigatePage(page + 1)}>Suivant</button>
      </div>
    </div>}
  </div>
}
