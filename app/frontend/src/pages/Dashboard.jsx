import { useEffect, useMemo, useState } from 'react'
import { fetchDashboard } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, scopedSources, formatDate, formatValue, labelOrigin, Status } from '../components/DataDisplay'
import PortfolioHero from '../components/PortfolioHero'
import { RISK_VALUE_SEGMENT_LABELS } from '../components/portfolio'

const MODEL_NAMES = { churn_probability: 'Churn — probabilité moyenne', default_probability: 'Défaut — probabilité moyenne', survival_3m: 'Survie à 3 mois', survival_6m: 'Survie à 6 mois', survival_12m: 'Survie à 12 mois', revenue_clv: 'CLV moyenne (revenu)', margin_clv: 'CLV moyenne (marge)', monthly_revenue: 'Revenu mensuel moyen', segment: 'Segment', risk_value_segment: 'Segment risque / valeur' }

function signedDelta(value, unit) {
  if (value == null) return 'Non comparable'
  const display = unit === 'ratio' ? formatValue(value * 100, 'pts') : formatValue(value, unit)
  return value > 0 ? `+${display}` : display
}

function Activity({ activity }) {
  if (!activity?.label) return <p className="muted">Instantané sans séries temporelles d’observation.</p>
  if (!activity.months.length) return <p className="muted">Aucune observation dans cette période. Couverture connue : {formatDate(activity.coverage_start)} — {formatDate(activity.coverage_end)}.</p>
  const max = Math.max(...activity.months.map(month => month.total))
  const visible = activity.months.slice(-24)
  return <div>
    <div className="panel-heading"><h3>{activity.label} par mois</h3><span className="card-meta">Couverture : {formatDate(activity.coverage_start)} — {formatDate(activity.coverage_end)}</span></div>
    <div className="chart-bars" role="group" aria-label={`${activity.label} par mois, volumes observés`}>
      {visible.map(month => <div className="chart-row" key={month.month}><span>{month.month}</span><div className="chart-track"><div className="chart-bar" style={{ width: `${100 * month.total / max}%` }} /></div><strong>{formatValue(month.total)}</strong></div>)}
    </div>
    {visible.length < activity.months.length && <details><summary>Voir les {activity.months.length} mois documentés</summary><table className="data-table"><thead><tr><th>Mois</th><th>Volume</th><th>Clients distincts</th></tr></thead><tbody>{activity.months.map(m => <tr key={m.month}><td>{m.month}</td><td>{formatValue(m.total)}</td><td>{formatValue(m.customers)}</td></tr>)}</tbody></table></details>}
  </div>
}

function SourceReport({ source, period }) {
  const activity = source.activity
  return <section className="panel dashboard-source">
    <div className="panel-heading"><h2>{SOURCES[source.source]}</h2><Status status={source.status} /></div>
    {!source.batch_id ? <p className="muted">Aucun lot publié pour cette source.</p> : source.reason === 'period_unavailable' ? <p className="alert info" role="status">Période non disponible pour ce volume. Choisissez « Toute la couverture » pour voir cette source.</p> : <>
      <p className="muted">{labelOrigin(source.data_origin)} · Lot {source.batch_id} · publié le {formatDate(source.published_at)}</p>
      <div className="dashboard-summary">
        <div className="metric-box"><div className="card-label">Clients du lot</div><strong className="metric-value">{formatValue(source.customer_count)}</strong><span className="card-meta">Registre Gold, instantané</span></div>
        {activity?.label && <><div className="metric-box"><div className="card-label">{activity.label} observés</div><strong className="metric-value">{formatValue(activity.total)}</strong><span className="card-meta">{period ? `Période précédente : ${formatValue(activity.previous_total)}` : 'Toute la couverture disponible'}</span></div>
          <div className="metric-box"><div className="card-label">Clients avec événements</div><strong className="metric-value">{formatValue(activity.customers)}</strong><span className="card-meta">Clients distincts dans la période</span></div></>}
      </div>
      <Activity activity={activity} />
      <h3>Indicateurs Gold</h3>
      <div className="table-wrap"><table className="data-table indicator-table"><thead><tr><th>Indicateur / définition</th><th>Valeur</th><th>Effectif calcul</th><th>Référence / horizon</th><th>Fraîcheur</th>{period && <><th>Précédent</th><th>Écart</th></>}</tr></thead><tbody>{source.indicators.map(metric => <tr key={metric.indicator_id}>
        <td><strong>{metric.title}</strong><small>{metric.definition}</small>{metric.grain === 'customer' && metric.basis === 'observation' && <small>Moyenne par client avec observation.</small>}{metric.reason && <small>Motif : {metric.reason}</small>}</td>
        <td>{formatValue(metric.value, metric.unit)}{metric.value == null && <small>{metric.unit}</small>}</td><td>{formatValue(metric.denominator)}</td>
        <td><small>{metric.basis === 'publication' ? 'Publication (instantané)' : 'Observation'}</small>{metric.reference_start && <>{formatDate(metric.reference_start)} — </>}{formatDate(metric.reference_end)}{metric.horizon && <small>Horizon : {metric.horizon}</small>}</td><td><Status status={metric.status} /></td>
        {period && <><td>{formatValue(metric.previous_value, metric.unit)}</td><td>{signedDelta(metric.delta, metric.unit)}</td></>}
      </tr>)}</tbody></table></div>
      <h3>Sorties des modèles</h3>
      {!source.models.length ? <p className="muted">Aucune sortie compatible publiée pour ce lot et cette période.</p> : <div className="metric-grid">{source.models.map((metric, index) => <article className="metric-box" key={`${metric.kind}-${metric.version}-${metric.horizon}-${metric.label || index}`}>
        <div className="panel-heading"><h3>{MODEL_NAMES[metric.kind] || metric.kind}{metric.label && ` · ${(metric.kind === 'risk_value_segment' && RISK_VALUE_SEGMENT_LABELS[metric.label]) || metric.label}`}</h3><Status status={metric.status} /></div>
        <strong className="metric-value">{formatValue(metric.value, metric.unit === 'catégorie' ? 'clients' : metric.unit)}</strong>
        <p className="card-meta">{formatValue(metric.denominator)} / {formatValue(metric.population)} résultat(s) · horizon {metric.horizon || 'non applicable'}</p>
        <p className="card-meta">Référence {formatDate(metric.reference_start)} — {formatDate(metric.reference_end)} · version {metric.version}</p>
        {period && <p className="card-meta">Précédent : {formatValue(metric.previous_value, metric.unit === 'catégorie' ? 'clients' : metric.unit)}</p>}
      </article>)}</div>}
    </>}
  </section>
}

export default function Dashboard() {
  const { profile } = useAuth()
  const allowed = useMemo(() => scopedSources(profile), [profile])
  const Title = allowed.length > 0 ? 'h2' : 'h1'
  const [source, setSource] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [filters, setFilters] = useState({})
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError(null); setResult(null)
    fetchDashboard(filters, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult(data) })
      .catch(err => { if (!controller.signal.aborted) setError(err.status === 403 ? 'Accès refusé à ce périmètre.' : err.message) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [filters])

  return (
    <div className="page">
      {allowed.length > 0 && <PortfolioHero sources={allowed} reports={result?.sources} failed={Boolean(error)} filteredSource={filters.source} />}
      <Title className="page-title">Dashboard décisionnel</Title>
      <p className="muted">Indicateurs des publications Gold et des modèles, par source et période d’observation.</p>
      <form className="filters" onSubmit={e => { e.preventDefault(); setFilters({ source, start, end }) }}>
        <label>Source<select value={source} onChange={e => setSource(e.target.value)}><option value="">Toutes les sources autorisées</option>{allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}</select></label>
        <label>Du<input type="date" value={start} onChange={e => setStart(e.target.value)} max={end || undefined} required={!!end} /></label>
        <label>Au<input type="date" value={end} onChange={e => setEnd(e.target.value)} min={start || undefined} required={!!start} /></label>
        <button className="btn-primary" type="submit" disabled={loading}>Appliquer</button>
        <button className="btn-secondary" type="button" onClick={() => { setStart(''); setEnd(''); setFilters({ source }) }}>Toute la couverture</button>
      </form>
      {loading && <p role="status">Calcul des indicateurs…</p>}
      {error && <div role="alert" className="alert error">{error}</div>}
      {result && <>
        <p className="muted">{result.period ? `Période : ${formatDate(result.period.start)} — ${formatDate(result.period.end)}. Comparaison : ${formatDate(result.previous_period.start)} — ${formatDate(result.previous_period.end)}.` : 'Toute la couverture disponible ; aucune période précédente sélectionnée.'} Seuil de fraîcheur : {result.freshness_days} jours.</p>
        {result.sources.map(item => <SourceReport key={item.source} source={item} period={result.period} />)}
      </>}
    </div>
  )
}
