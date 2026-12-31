import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { fetchCustomers } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, scopedSources, labelOrigin, formatDate, Status } from '../components/DataDisplay'

export default function Customers() {
  const { profile } = useAuth()
  const allowed = scopedSources(profile)
  const [params, setParams] = useSearchParams()
  const [source, setSource] = useState(params.get('source') || '')
  const [query, setQuery] = useState(params.get('q') || '')
  const [origin, setOrigin] = useState(params.get('origin') || '')
  const [pageSize, setPageSize] = useState(params.get('page_size') || '25')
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
    fetchCustomers({ ...filters, page, page_size: filters.page_size || 25 }, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult(data) })
      .catch(err => { if (!controller.signal.aborted) setError(err.code === 'forbidden_scope'
        ? "Accès refusé : ce périmètre de données n'est pas accordé à votre compte."
        : (err.message || 'Erreur lors du chargement.')) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [current, page])

  function load(e) {
    e.preventDefault()
    setParams({ ...(source && { source }), ...(query.trim() && { q: query.trim() }), ...(origin && { origin }), page: '1', page_size: pageSize })
  }

  function navigatePage(next) {
    const updated = new URLSearchParams(params)
    updated.set('page', String(next))
    setParams(updated)
  }

  return (
    <div className="page">
      <h1>Clients</h1>
      <p className="muted">Explorez les clients des lots Gold publiés et ouvrez leur fiche.</p>

      <form className="filters" onSubmit={load}>
        <label>
          Source
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">Toutes (selon scopes)</option>
            {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
          </select>
        </label>
        <label>Identifiant client<input value={query} maxLength={200} onChange={e => setQuery(e.target.value)} placeholder="Rechercher un identifiant" /></label>
        <label>Origine<select value={origin} onChange={e => setOrigin(e.target.value)}><option value="">Toutes</option><option value="observed">Observée</option><option value="synthetic">Synthétique</option><option value="replayed">Rejouée</option></select></label>
        <label>Par page<select value={pageSize} onChange={e => setPageSize(e.target.value)}>{[10, 25, 50, 100].map(n => <option key={n}>{n}</option>)}</select></label>
        <button className="btn-primary" type="submit" disabled={loading}>Rechercher</button>
      </form>

      {loading && <p role="status">Chargement des clients…</p>}
      {error && <div className="alert error">{error}</div>}
      {result && (
        <div className="panel">
          <div className="panel-heading"><h2>Résultats</h2><span>{result.meta.total.toLocaleString('fr-FR')} client(s)</span></div>
          {result.sources.some(s => s.status === 'unavailable') && <p className="muted">Sources sans lot publié : {result.sources.filter(s => s.status === 'unavailable').map(s => SOURCES[s.source]).join(', ')}.</p>}
          {result.items.length === 0 ? <p role="status">Aucun client pour ces filtres.</p> : <div className="table-wrap"><table className="data-table">
            <thead><tr><th>Identifiant</th><th>Source</th><th>Origine</th><th>Lot</th><th>Publication</th><th>Fraîcheur</th></tr></thead>
            <tbody>{result.items.map(c => <tr key={c.customer_key}>
              <td><Link className="data-link" to={`/customers/${encodeURIComponent(c.customer_key)}`} state={{ from: `?${current}` }}>{c.customer_key}</Link></td>
              <td>{SOURCES[c.source]}</td><td>{labelOrigin(c.data_origin)}</td><td className="nowrap">{c.batch_id}</td><td className="nowrap">{formatDate(c.published_at)}</td><td><Status status={c.status} /></td>
            </tr>)}</tbody>
          </table></div>}
          <div className="pagination"><button className="btn-secondary" disabled={page <= 1 || loading} onClick={() => navigatePage(page - 1)}>Précédent</button><span>Page {page} / {Math.max(1, Math.ceil(result.meta.total / result.meta.page_size))}</span><button className="btn-secondary" disabled={page * result.meta.page_size >= result.meta.total || loading} onClick={() => navigatePage(page + 1)}>Suivant</button></div>
        </div>
      )}
    </div>
  )
}
