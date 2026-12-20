import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { fetchProposals } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, scopedSources, formatDate, formatValue } from '../components/DataDisplay'
import { Code, Ident, PROPOSAL_STATUS, REASON_LABELS, SimulatedBadge, StatusBadge, amount, errorMessage } from '../components/ProposalDisplay'

const RETENTION_SOURCES = ['telco', 'kkbox']

export default function Proposals() {
  const { profile } = useAuth()
  const allowed = scopedSources(profile).filter(source => RETENTION_SOURCES.includes(source))
  const [params, setParams] = useSearchParams()
  const [source, setSource] = useState(params.get('source') || '')
  const [status, setStatus] = useState(params.get('status') || '')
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
    const filters = Object.fromEntries(new URLSearchParams(current))
    fetchProposals({ ...filters, page, page_size: 25 }, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult(data) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [current, page])

  function apply(e) {
    e.preventDefault()
    setParams({ ...(source && { source }), ...(status && { status }), page: '1' })
  }

  function navigatePage(next) {
    const updated = new URLSearchParams(params)
    updated.set('page', String(next))
    setParams(updated)
  }

  return (
    <div className="page">
      <h1>Propositions de rétention</h1>
      <p className="muted">Propositions préparées par le Retention Agent à partir des règles et du catalogue d’offres. Consultation seule : la décision relève du manager.</p>

      <form className="filters" onSubmit={apply}>
        <label>
          Source
          <select value={source} onChange={e => setSource(e.target.value)}>
            <option value="">Toutes (selon scopes)</option>
            {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
          </select>
        </label>
        <label>
          Statut
          <select value={status} onChange={e => setStatus(e.target.value)}>
            <option value="">Tous</option>
            {Object.entries(PROPOSAL_STATUS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <button className="btn-primary" type="submit" disabled={loading}>Filtrer</button>
      </form>

      {loading && <p role="status">Chargement des propositions…</p>}
      {error && <div role="alert" className="alert error">{error}</div>}
      {result && (
        <div className="panel">
          <div className="panel-heading"><h2>Propositions</h2><span>{result.meta.total.toLocaleString('fr-FR')} proposition(s)</span></div>
          {result.items.length === 0 ? <p role="status" className="muted">Aucune proposition pour ces filtres. En données réelles, aucun client n’est éligible tant que les scores de churn et de CLV ne sont pas publiés ensemble pour une même source.</p> : <div className="table-wrap"><table className="data-table proposals-table">
            <thead><tr><th>Client</th><th>Source</th><th>Offre</th><th>Coût</th><th>Statut</th><th>Données</th><th>Préparée le</th></tr></thead>
            <tbody>{result.items.map(item => <tr key={item.proposal_id}>
              <td><Link className="data-link" to={`/proposals/${encodeURIComponent(item.proposal_id)}`} state={{ from: `?${current}` }}><Ident value={item.customer_key} /></Link></td>
              <td>{SOURCES[item.source]}</td>
              <td>{item.offer_label}</td>
              <td>{item.amount_unit === 'source' ? formatValue(item.cost) : amount(item.cost, item.amount_unit)}</td>
              <td><StatusBadge status={item.status} />{item.status_reason && <small className="cell-note">{REASON_LABELS[item.status_reason] || <Code value={item.status_reason} />}</small>}</td>
              <td>{item.is_simulated ? <SimulatedBadge simulated /> : 'Observées'}</td>
              <td>{formatDate(item.created_at)}</td>
            </tr>)}</tbody>
          </table><p className="card-meta">Coûts simulés dans l’unité de la source, sans conversion entre sources.</p></div>}
          <div className="pagination"><button className="btn-secondary" disabled={page <= 1 || loading} onClick={() => navigatePage(page - 1)}>Précédent</button><span>Page {page} / {Math.max(1, Math.ceil(result.meta.total / result.meta.page_size))}</span><button className="btn-secondary" disabled={page * result.meta.page_size >= result.meta.total || loading} onClick={() => navigatePage(page + 1)}>Suivant</button></div>
        </div>
      )}
    </div>
  )
}
