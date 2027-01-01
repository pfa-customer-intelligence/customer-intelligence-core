import { useEffect, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { fetchCustomer } from '../api/client'
import { segmentName } from '../components/portfolio'
import { SOURCES, formatDate, formatReason, formatValue, labelOrigin, Status } from '../components/DataDisplay'
import { byImportance, featureName } from '../components/featureNames'

const LABELS = { contract: 'Contrat', tenure_months: 'Ancienneté (mois)', monthly_charge: 'Frais mensuels (unité source)', observed_churn: 'Churn observé (0/1)', registered_at: 'Inscription', registered_via: 'Canal d’inscription', observed_default_120d: 'Défaut observé à 120 jours (0/1)', registry_key: 'Clé registre', churn_probability: 'Probabilité de churn', default_probability: 'Probabilité de défaut', survival_3m: 'Survie à 3 mois', survival_6m: 'Survie à 6 mois', survival_12m: 'Survie à 12 mois', revenue_clv: 'CLV de revenu', margin_clv: 'CLV de marge', monthly_revenue: 'Revenu mensuel', segment: 'Segment', risk_value_segment: 'Segment risque / valeur' }

// Deux modèles distincts : leurs probabilités ne sont pas complémentaires.
const CHURN_PERIOD = { telco: 'pendant le trimestre observé', kkbox: 'dans les 30 jours après l’expiration de l’abonnement' }
const CHURN_AND_SURVIVAL = 'La survie estime la chance de rester pendant les mois suivants, à partir de l’ancienneté actuelle. Ce sont deux modèles différents : leur somme ne fait pas 100 %.'

export default function CustomerDetail() {
  const key = useParams()['*']
  const location = useLocation()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    const controller = new AbortController()
    setData(null); setError(null)
    fetchCustomer(key, controller.signal).then(value => { if (!controller.signal.aborted) setData(value) }).catch(err => {
      if (!controller.signal.aborted) setError(err.status === 403 ? 'Accès refusé à cette source.' : err.message)
    })
    return () => controller.abort()
  }, [key])

  // Une source sans valeur ni fin de période n'affiche pas une colonne entière de « Non disponible ».
  const has = field => data.history.items.some(row => row[field] != null)

  return <div className="page">
    <Link className="data-link" to={`/customers${location.state?.from || ''}`}>← Retour aux clients</Link>
    <h1>Fiche client</h1><p className="muted">{key}</p>
    {error && <div role="alert" className="alert error">{error}</div>}
    {!data && !error && <p role="status">Chargement de la fiche…</p>}
    {data && <>
      <section className="panel detail-section"><div className="panel-heading"><h2>Profil · {SOURCES[data.source]}</h2><Status status={data.status} /></div>
        <p className="muted">{labelOrigin(data.data_origin)} · Lot {data.batch_id} · publié le {formatDate(data.published_at)}</p>
        <dl className="detail-grid">{Object.entries(data.profile).map(([field, value]) => <div key={field}><dt>{LABELS[field] || field}</dt><dd>{field === 'registered_at' ? formatDate(value) : formatValue(value)}</dd></div>)}</dl>
      </section>
      <section className="panel detail-section"><h2>Scores, valeur et explications</h2>
        {!data.metrics.length && <p className="muted">Aucun résultat de modèle publié pour ce client.</p>}
        <div className="metric-grid">{data.metrics.map(metric => <article key={metric.kind} className="metric-box"><div className="panel-heading"><h3>{LABELS[metric.kind] || metric.kind}</h3><Status status={metric.status} /></div>
          <strong className="metric-value">{metric.label && metric.unit === 'catégorie' ? segmentName(metric.label) : formatValue(metric.value, metric.unit)}</strong>
          <p className="card-meta">Horizon : {metric.horizon || 'Non applicable'} · référence {formatDate(metric.as_of)} · version {metric.version}</p>
          {metric.reason && <p className="card-meta">Motif : {formatReason(metric.reason)}</p>}
          {metric.explanations.segment_reason && <p>Motif : {formatReason(metric.explanations.segment_reason)}</p>}
          {metric.explanations.threshold != null && <p className="card-meta">Seuil de décision : {formatValue(metric.explanations.threshold, 'ratio')}</p>}
          {metric.explanations.value_threshold != null && <p className="card-meta">Valeur forte : CLV au-dessus de la médiane du lot, {formatValue(metric.explanations.value_threshold, 'source')}</p>}
          {!!Object.keys(metric.explanations.shap_log_odds || {}).length && <details><summary>Variables les plus importantes (SHAP, log-cotes)</summary><p className="card-meta">Une valeur positive augmente le risque estimé, une valeur négative le réduit.</p><dl className="detail-grid">{byImportance(metric.explanations.shap_log_odds).map(([name, value]) => <div key={name}><dt>{featureName(name)}</dt><dd>{formatValue(value)}</dd></div>)}</dl></details>}
        </article>)}</div>
        {['churn_probability', 'survival_3m'].every(kind => data.metrics.some(metric => metric.kind === kind && metric.value != null)) && <p className="muted">Le churn estime le risque de départ {CHURN_PERIOD[data.source]}. {CHURN_AND_SURVIVAL}</p>}
      </section>
      <section className="panel detail-section"><h2>Historique</h2>
        {data.history.status === 'undated_snapshot' ? <p className="muted">Cet export ne contient pas d’historique daté.</p> : !data.history.items.length ? <p className="muted">Aucun événement daté disponible.</p> : <><p className="muted">{data.history.items.length} événements les plus récents sur {data.history.total.toLocaleString('fr-FR')}.</p><div className="table-wrap"><table className="data-table"><thead><tr><th>Date</th><th>Événement</th>{has('value') && <th>Valeur</th>}{has('end_at') && <th>Fin de période</th>}</tr></thead><tbody>{data.history.items.map(row => <tr key={`${row.event_type}:${row.row_number}`}><td>{formatDate(row.event_at)}</td><td>{row.event_type}</td>{has('value') && <td>{formatValue(row.value, row.unit || (row.event_type === 'Opération' ? 'unités brutes, devise inconnue' : undefined))}</td>}{has('end_at') && <td>{row.end_at ? formatDate(row.end_at) : '—'}</td>}</tr>)}</tbody></table></div></>}
      </section>
    </>}
  </div>
}
