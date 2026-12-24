import { useEffect, useMemo, useState } from 'react'
import { createExport, downloadExport, fetchAlertRules, fetchAlerts, fetchExportAudit, fetchExports } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, formatDate, scopedSources } from '../components/DataDisplay'
import { PROPOSAL_STATUS, errorMessage, label } from '../components/ProposalDisplay'

const ALERT_SEVERITIES = { haute: 'Haute', moyenne: 'Moyenne', basse: 'Basse' }
const RESOURCES = { customers: 'Clients', proposals: 'Propositions', indicators: 'Indicateurs' }
const FORMATS = { csv: 'CSV', json: 'JSON' }
const ORIGINS = { observed: 'Observée', synthetic: 'Synthétique', replayed: 'Rejouée' }
const AUDIT_EVENTS = { export_created: 'Export créé', export_downloaded: 'Export téléchargé' }

function newKey() {
  const random = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`
  return `exp-${random}`.slice(0, 128)
}

function filtersSummary(filters) {
  const entries = Object.entries(filters || {})
  return entries.length ? entries.map(([key, value]) => `${key}=${value}`).join(', ') : 'aucun'
}

function AuditDetail({ detail }) {
  return <>
    {RESOURCES[detail.resource] || detail.resource} • {FORMATS[detail.format] || detail.format} • {detail.row_count} ligne(s)
    {detail.filters && <div>Filtres : <code>{filtersSummary(detail.filters)}</code></div>}
    <div>Empreinte : <code title={detail.sha256}>{detail.sha256.slice(0, 12)}…</code></div>
  </>
}

export default function AlertsExports() {
  const { profile } = useAuth()
  const allowed = useMemo(() => scopedSources(profile), [profile])
  const isAdmin = Boolean(profile?.roles?.includes('admin'))

  const [rules, setRules] = useState(null)
  const [rulesError, setRulesError] = useState(null)
  const [alertSource, setAlertSource] = useState('')
  const [alertSeverity, setAlertSeverity] = useState('')
  const [alertRule, setAlertRule] = useState('')
  const [alertPage, setAlertPage] = useState(1)
  const [alerts, setAlerts] = useState(null)
  const [alertsError, setAlertsError] = useState(null)
  const [alertsReload, setAlertsReload] = useState(0)

  const [resource, setResource] = useState('customers')
  const [format, setFormat] = useState('csv')
  const [source, setSource] = useState('')
  const [search, setSearch] = useState('')
  const [origin, setOrigin] = useState('')
  const [status, setStatus] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [busy, setBusy] = useState(false)
  const [exportsData, setExportsData] = useState(null)
  const [exportsError, setExportsError] = useState(null)
  const [exportsNotice, setExportsNotice] = useState(null)
  const [exportsReload, setExportsReload] = useState(0)
  const [auditData, setAuditData] = useState(null)
  const [auditError, setAuditError] = useState(null)

  useEffect(() => {
    const controller = new AbortController()
    fetchAlertRules(controller.signal)
      .then(setRules)
      .catch(err => { if (err.name !== 'AbortError') setRulesError(errorMessage(err)) })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setAlertsError(null)
    fetchAlerts({
      source: alertSource || undefined,
      severity: alertSeverity || undefined,
      rule: alertRule || undefined,
      page: alertPage,
      page_size: 20,
    }, controller.signal)
      .then(setAlerts)
      .catch(err => { if (err.name !== 'AbortError') setAlertsError(errorMessage(err)) })
    return () => controller.abort()
  }, [alertSource, alertSeverity, alertRule, alertPage, alertsReload])

  useEffect(() => {
    const controller = new AbortController()
    setExportsError(null)
    fetchExports({ page_size: 50 }, controller.signal)
      .then(setExportsData)
      .catch(err => { if (err.name !== 'AbortError') setExportsError(errorMessage(err)) })
    return () => controller.abort()
  }, [exportsReload])

  useEffect(() => {
    if (!isAdmin) return undefined
    const controller = new AbortController()
    setAuditError(null)
    fetchExportAudit({ page_size: 50 }, controller.signal)
      .then(setAuditData)
      .catch(err => { if (err.name !== 'AbortError') setAuditError(errorMessage(err)) })
    return () => controller.abort()
  }, [isAdmin, exportsReload])

  function resetAlertPage(setter) {
    return value => { setter(value); setAlertPage(1) }
  }

  async function submitExport(event) {
    event.preventDefault()
    setBusy(true)
    setExportsError(null)
    setExportsNotice(null)
    const filters = {}
    if (source) filters.source = source
    if (resource === 'customers') {
      if (search.trim()) filters.q = search.trim()
      if (origin) filters.origin = origin
    } else if (resource === 'proposals') {
      if (status) filters.status = status
    } else if (resource === 'indicators') {
      if (start) filters.start = start
      if (end) filters.end = end
    }
    try {
      const result = await createExport({ resource, format, filters }, newKey())
      setExportsNotice(result.replayed
        ? `Rejeu idempotent : export ${result.export_id.slice(0, 8)} déjà créé (${result.row_count} ligne(s)).`
        : `Export ${result.export_id.slice(0, 8)} créé : ${result.row_count} ligne(s), empreinte ${result.sha256.slice(0, 12)}…`)
      setExportsReload(value => value + 1)
    } catch (err) {
      setExportsError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function download(record) {
    setBusy(true)
    setExportsError(null)
    setExportsNotice(null)
    try {
      const { blob, filename } = await downloadExport(record.export_id)
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = filename
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      URL.revokeObjectURL(url)
      setExportsNotice(`Téléchargement de ${filename} lancé (accès journalisé).`)
      setExportsReload(value => value + 1)
    } catch (err) {
      setExportsError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return <div className="page">
    <h1>Alertes et exports</h1>
    <p className="muted">Alertes calculées à la demande depuis les états persistés (publications, propositions, tickets, budgets, campagnes) et exports filtrés dans votre périmètre. Chaque téléchargement est journalisé et chaque création est idempotente.</p>

    <section className="panel detail-section">
      <div className="panel-heading">
        <h2>Alertes internes</h2>
        <span>{rules ? `${rules.rule_version} • ${rules.rule_fingerprint.slice(0, 12)}…` : 'Chargement des règles…'}</span>
      </div>
      {rulesError && <div role="alert" className="alert error">{rulesError}</div>}
      <div className="filters">
        <label>Source
          <select value={alertSource} onChange={e => resetAlertPage(setAlertSource)(e.target.value)}>
            <option value="">Toutes mes sources</option>
            {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
          </select>
        </label>
        <label>Sévérité
          <select value={alertSeverity} onChange={e => resetAlertPage(setAlertSeverity)(e.target.value)}>
            <option value="">Toutes</option>
            {Object.entries(ALERT_SEVERITIES).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
          </select>
        </label>
        <label>Règle
          <select value={alertRule} onChange={e => resetAlertPage(setAlertRule)(e.target.value)}>
            <option value="">Toutes</option>
            {(rules?.rules || []).map(rule => <option key={rule.rule_id} value={rule.rule_id}>{rule.rule_id}</option>)}
          </select>
        </label>
        <button className="btn-secondary" type="button" onClick={() => setAlertsReload(value => value + 1)}>Actualiser</button>
      </div>
      {alertsError && <div role="alert" className="alert error">{alertsError}</div>}
      {!alerts && !alertsError && <p role="status">Chargement des alertes…</p>}
      {alerts && alerts.items.length === 0 && <p className="muted">Aucune alerte sur ce périmètre et ces filtres.</p>}
      {alerts && alerts.items.length > 0 && <div className="table-wrap">
        <table className="data-table alerts-table">
          <thead><tr><th>Sévérité</th><th>Règle</th><th>Source</th><th>Alerte</th><th>Ressource</th><th>Date</th></tr></thead>
          <tbody>{alerts.items.map(alert => <tr key={alert.alert_id}>
            <td><span className={`severity-badge severity-${alert.severity}`}>{label(ALERT_SEVERITIES, alert.severity)}</span></td>
            <td><code>{alert.rule_id}</code></td>
            <td>{SOURCES[alert.source] || alert.source}</td>
            <td><strong>{alert.title}</strong><div className="muted-cell">{alert.message}</div></td>
            <td><code>{alert.resource_type}:{alert.resource_id.slice(0, 12)}</code></td>
            <td>{formatDate(alert.occurred_at)}</td>
          </tr>)}</tbody>
        </table>
      </div>}
      {alerts && alerts.meta.total > alerts.meta.page_size && <div className="pagination">
        <button className="btn-secondary" type="button" disabled={alertPage <= 1}
          onClick={() => setAlertPage(alertPage - 1)}>Précédent</button>
        <span>Page {alerts.meta.page} / {Math.ceil(alerts.meta.total / alerts.meta.page_size)} ({alerts.meta.total} alerte(s))</span>
        <button className="btn-secondary" type="button" disabled={alertPage * alerts.meta.page_size >= alerts.meta.total}
          onClick={() => setAlertPage(alertPage + 1)}>Suivant</button>
      </div>}
    </section>

    <section className="panel detail-section">
      <h2>Créer un export</h2>
      <p className="muted">Le fichier est figé côté serveur (empreinte SHA-256) et rejoué à l'identique avec la même clé d'idempotence. CSV UTF-8 ou JSON.</p>
      <form className="filters" onSubmit={submitExport}>
        <label>Ressource
          <select value={resource} onChange={e => setResource(e.target.value)}>
            {Object.entries(RESOURCES).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
          </select>
        </label>
        <label>Format
          <select value={format} onChange={e => setFormat(e.target.value)}>
            {Object.entries(FORMATS).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
          </select>
        </label>
        <label>Source
          <select value={source} onChange={e => setSource(e.target.value)}>
            <option value="">Toutes mes sources</option>
            {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
          </select>
        </label>
        {resource === 'customers' && <>
          <label>Recherche<input value={search} onChange={e => setSearch(e.target.value)} maxLength={200} placeholder="Clé client…" /></label>
          <label>Origine
            <select value={origin} onChange={e => setOrigin(e.target.value)}>
              <option value="">Toutes</option>
              {Object.entries(ORIGINS).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
            </select>
          </label>
        </>}
        {resource === 'proposals' && <label>Statut
          <select value={status} onChange={e => setStatus(e.target.value)}>
            <option value="">Tous</option>
            {Object.entries(PROPOSAL_STATUS).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
          </select>
        </label>}
        {resource === 'indicators' && <>
          <label>Début<input type="date" value={start} onChange={e => setStart(e.target.value)} /></label>
          <label>Fin<input type="date" value={end} onChange={e => setEnd(e.target.value)} /></label>
        </>}
        <button className="btn-primary" type="submit" disabled={busy}>Générer l'export</button>
      </form>
      {resource === 'indicators' && <p className="muted">Renseigner les deux dates (période complète) pour comparer avec la période précédente.</p>}
      {exportsError && <div role="alert" className="alert error">{exportsError}</div>}
      {exportsNotice && <div role="status" className="alert success">{exportsNotice}</div>}
    </section>

    <section className="panel detail-section">
      <div className="panel-heading">
        <h2>Mes exports</h2>
        <span>{exportsData ? `${exportsData.meta.total} export(s)` : 'Chargement…'}</span>
      </div>
      {!exportsData && !exportsError && <p role="status">Chargement des exports…</p>}
      {exportsData && exportsData.items.length === 0 && <p className="muted">Aucun export pour le moment.</p>}
      {exportsData && exportsData.items.length > 0 && <div className="table-wrap">
        <table className="data-table exports-table">
          <thead><tr><th>Créé le</th><th>Ressource</th><th>Format</th><th>Filtres</th><th>Lignes</th><th>Empreinte</th><th></th></tr></thead>
          <tbody>{exportsData.items.map(record => <tr key={record.export_id}>
            <td>{formatDate(record.created_at)}</td>
            <td>{RESOURCES[record.resource] || record.resource}</td>
            <td>{FORMATS[record.format] || record.format}</td>
            <td><code>{filtersSummary(record.filters)}</code></td>
            <td>{record.row_count}</td>
            <td><code title={record.sha256}>{record.sha256.slice(0, 12)}…</code></td>
            <td><button className="btn-secondary" type="button" disabled={busy} onClick={() => download(record)}>Télécharger</button></td>
          </tr>)}</tbody>
        </table>
      </div>}
    </section>

    {isAdmin && <section className="panel detail-section">
      <div className="panel-heading">
        <h2>Journal d'audit des exports</h2>
        <span>rôle admin</span>
      </div>
      {auditError && <div role="alert" className="alert error">{auditError}</div>}
      {!auditData && !auditError && <p role="status">Chargement du journal…</p>}
      {auditData && auditData.items.length === 0 && <p className="muted">Aucun événement d'audit.</p>}
      {auditData && auditData.items.length > 0 && <div className="table-wrap">
        <table className="data-table audit-table">
          <thead><tr><th>Date</th><th>Événement</th><th>Acteur</th><th>Export</th><th>Sources</th><th>Détail</th></tr></thead>
          <tbody>{auditData.items.map(event => <tr key={event.event_id}>
            <td>{formatDate(event.created_at)}</td>
            <td>{label(AUDIT_EVENTS, event.event_type)}</td>
            <td><code>{event.actor}</code></td>
            <td><code>{event.export_id ? event.export_id.slice(0, 8) : '—'}</code></td>
            <td>{event.sources.map(item => SOURCES[item] || item).join(', ')}</td>
            <td><AuditDetail detail={event.detail} /></td>
          </tr>)}</tbody>
        </table>
      </div>}
    </section>}
  </div>
}
