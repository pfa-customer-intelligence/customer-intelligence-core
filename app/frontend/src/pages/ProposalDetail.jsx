import { useEffect, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { decideProposal, fetchDecision, fetchProposal, recoverTicket, reviseProposal } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, formatDate, formatValue } from '../components/DataDisplay'
import { Code, Codes, DECISION_LABELS, Ident, REASON_LABELS, SimulatedBadge, StatusBadge, amount, errorMessage, label, ratio } from '../components/ProposalDisplay'
import ProposalHero from '../components/ProposalHero'
import { byImportance, featureName } from '../components/featureNames'

const EVENT_LABELS = {
  prepared: 'Préparée par l’agent', text_drafted: 'Texte rédigé et validé', text_rejected: 'Texte rejeté par la validation',
  llm_failed: 'Rédaction en échec', checks_passed: 'Contrôles métier réussis', checks_failed: 'Contrôles métier en échec',
  put_on_hold: 'Mise en attente de décision', run_stopped: 'Exécution arrêtée',
  decision_approved: 'Approuvée par le manager', decision_refused: 'Refusée par le manager',
  decision_review_requested: 'Réexamen demandé par le manager', proposal_revised: 'Révisée : nouvelle version à valider',
  ticket_creation_failed: 'Échec de création du ticket CRM',
}

const MIN_REASON_LENGTH = 3

function Field({ label, children }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>
}

function OfferReasons({ title, items, empty }) {
  return <section className="panel detail-section"><h2>{title}</h2>
    {!items.length ? <p className="muted">{empty}</p> : <div className="table-wrap"><table className="data-table">
      <thead><tr><th>Offre</th><th>Motifs</th></tr></thead>
      <tbody>{items.map(item => <tr key={item.offer_id}><td><Code value={item.offer_id} /></td><td><Codes values={item.reasons} /></td></tr>)}</tbody>
    </table></div>}
  </section>
}

export default function ProposalDetail() {
  const { proposalId } = useParams()
  const location = useLocation()
  const { hasRole } = useAuth()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(null)
  const [decisionRecord, setDecisionRecord] = useState(null)
  const isManager = hasRole('manager')

  useEffect(() => {
    const controller = new AbortController()
    setData(null); setError(null); setRevision(null)
    fetchProposal(proposalId, controller.signal)
      .then(value => { if (!controller.signal.aborted) setData(value) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [proposalId])

  useEffect(() => {
    if (!data || data.status !== 'a_reexaminer') { setRevision(null); return }
    setRevision(current => current?.version === data.proposal_version ? current : {
      version: data.proposal_version, reason: '',
      justification: data.justification || '', texte_commercial: data.texte_commercial || '',
    })
  }, [data])

  useEffect(() => {
    setDecisionRecord(null)
    if (!isManager || data?.status !== 'approuvee') return
    const controller = new AbortController()
    fetchDecision(proposalId, controller.signal)
      .then(value => { if (!controller.signal.aborted) setDecisionRecord(value) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [proposalId, data?.status, data?.proposal_version, isManager])

  async function decide(decision) {
    if (!data) return
    setBusy(true); setError(null); setNotice(null)
    try {
      const result = await decideProposal(proposalId, { decision, proposal_version: data.proposal_version })
      setNotice(decision === 'approuvee'
        ? `Proposition approuvée — ticket ${result.ticket_id || 'en cours de création'}.`
        : `Décision enregistrée : ${label(DECISION_LABELS, result.decision)}.`)
      const refreshed = await fetchProposal(proposalId)
      setData(refreshed)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  function editRevision(field, value) {
    setRevision(current => ({ ...current, [field]: value }))
  }

  async function revise(e) {
    e.preventDefault()
    if (!data || !revision) return
    const reason = revision.reason.trim()
    if (reason.length < MIN_REASON_LENGTH) {
      setError(`Le motif de la révision est obligatoire (${MIN_REASON_LENGTH} caractères minimum).`)
      return
    }
    setBusy(true); setError(null); setNotice(null)
    try {
      await reviseProposal(proposalId, {
        proposal_version: data.proposal_version, reason,
        justification: revision.justification, texte_commercial: revision.texte_commercial,
      })
      setNotice('Proposition révisée : nouvelle version en attente d’un nouvel accord.')
      const refreshed = await fetchProposal(proposalId)
      setData(refreshed)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function recover() {
    setBusy(true); setError(null); setNotice(null)
    try {
      const result = await recoverTicket(proposalId, {})
      setNotice('Ticket CRM créé à partir de l’accord enregistré.')
      setDecisionRecord(current => ({ ...current, ticket_id: result.ticket_id, error_code: null }))
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const scores = data?.scores || {}
  const reasonTooShort = revision && revision.reason.trim().length < MIN_REASON_LENGTH
  return <div className="page">
    <Link className="data-link" to={`/proposals${location.state?.from || ''}`}>← Retour aux propositions</Link>
    {data ? <ProposalHero proposal={data} /> : <h1>Proposition de rétention</h1>}
    {error && <div role="alert" className="alert error">{error}</div>}
    {!data && !error && <p role="status">Chargement de la proposition…</p>}
    {data && <>
      <p className="muted"><Ident value={data.customer_key} /> · {SOURCES[data.source]} · version {data.proposal_version}</p>
      <section className="panel detail-section">
        <div className="panel-heading"><h2>{data.offer_label}</h2><span className="badge-row"><SimulatedBadge simulated={data.is_simulated} /><StatusBadge status={data.status} /></span></div>
        {notice && <div role="status" className="alert success">{notice}</div>}
        {data.status_reason && <div className="alert warning">Proposition restée « préparée » : {REASON_LABELS[data.status_reason] || <Code value={data.status_reason} />}.</div>}
        <dl className="detail-grid">
          <Field label="Offre"><Code value={data.offer_id} /> (<Code value={data.offer_version} />)</Field>
          <Field label="Coût simulé">{amount(data.cost, data.amount_unit)}</Field>
          <Field label="Score de classement">{formatValue(data.rank_score)}</Field>
          <Field label="Budget engagé">{data.budget_engaged ? 'Oui' : 'Non (aucun engagement avant décision)'}</Field>
          <Field label="Préparée le">{formatDate(data.created_at)}</Field>
          <Field label="Préparée par">{data.prepared_by}</Field>
          {data.campaign_id && <Field label="Campagne"><Link className="data-link" to={`/campaigns/${encodeURIComponent(data.campaign_id)}`}>{data.campaign_id.slice(0, 8)}</Link></Field>}
        </dl>
        <p className="card-meta">Provenance : {data.provenance}</p>
        {isManager && data.status === 'en_attente' && <div className="decision-actions">
          <button className="btn-primary" disabled={busy} onClick={() => decide('approuvee')}>Approuver</button>
          <button className="btn-secondary" disabled={busy} onClick={() => decide('refusee')}>Refuser</button>
          <button className="btn-secondary" disabled={busy} onClick={() => decide('a_reexaminer')}>Demander un réexamen</button>
        </div>}
        {isManager && data.status === 'approuvee' && decisionRecord && <div className="decision-record">
          <p className="card-meta">Approuvée par {decisionRecord.decided_by} le {formatDate(decisionRecord.decided_at)} · budget engagé : {amount(decisionRecord.budget_amount, decisionRecord.amount_unit)}</p>
          {decisionRecord.ticket_id
            ? <Link className="data-link" to={`/crm/tickets/${encodeURIComponent(decisionRecord.ticket_id)}`}>Voir le ticket CRM</Link>
            : <>
              <div className="alert warning">L’accord est enregistré mais le ticket CRM n’a pas été créé.</div>
              <button className="btn-primary" disabled={busy} onClick={recover}>Relancer la création du ticket</button>
            </>}
        </div>}
        {isManager && data.status === 'a_reexaminer' && revision && <form className="revision-form" onSubmit={revise} noValidate>
          <h3 className="sub-heading">Réviser la proposition</h3>
          <p className="card-meta">La révision crée une nouvelle version, remise en attente d’un nouvel accord. L’offre reste inchangée.</p>
          <label>Motif de la révision (obligatoire)
            <input value={revision.reason} required minLength={MIN_REASON_LENGTH} maxLength={1000}
              aria-invalid={reasonTooShort || undefined} onChange={e => editRevision('reason', e.target.value)} />
            {reasonTooShort && <small className="field-hint">{MIN_REASON_LENGTH} caractères minimum.</small>}
          </label>
          <label>Justification (analyste)
            <textarea rows={5} maxLength={3000} value={revision.justification} onChange={e => editRevision('justification', e.target.value)} />
          </label>
          <label>Texte commercial (client)
            <textarea rows={4} maxLength={2000} value={revision.texte_commercial} onChange={e => editRevision('texte_commercial', e.target.value)} />
          </label>
          <button className="btn-primary" type="submit" disabled={busy || reasonTooShort}>Enregistrer la nouvelle version</button>
        </form>}
        {!isManager && <p className="card-meta">La décision (approbation, refus, ticket CRM) relève du manager ; cette page est en consultation seule.</p>}
      </section>

      <section className="panel detail-section"><h2>Scores et versions</h2>
        <dl className="detail-grid">
          <Field label="Probabilité de churn">{ratio(scores.probability)}</Field>
          <Field label="Modèle de churn"><Code value={scores.model_version} /></Field>
          <Field label="Date du score">{formatDate(scores.prediction_at)}</Field>
          <Field label="CLV de revenu">{amount(scores.revenue_clv, scores.amount_unit)}</Field>
          <Field label="Version CLV"><Code value={scores.clv_version} /></Field>
          <Field label="Date CLV">{formatDate(scores.as_of)}</Field>
          <Field label="Segment risque / valeur"><Code value={scores.segment} /></Field>
          <Field label="Origine des données"><Code value={scores.data_origin} /></Field>
        </dl>
        {scores.top_shap ? <details><summary>Principales contributions SHAP (log-cotes)</summary><dl className="detail-grid">{byImportance(scores.top_shap).map(([name, value]) => <Field key={name} label={featureName(name)}>{formatValue(value)}</Field>)}</dl></details>
          : <p className="card-meta">Explications SHAP indisponibles (<Code value={scores.top_shap_reason} />).</p>}
      </section>

      <section className="panel detail-section"><h2>Règles appliquées</h2>
        <dl className="detail-grid">
          <Field label="Règles"><Code value={data.rules_version} /></Field>
          <Field label="Catalogue"><Code value={data.catalog_version} /></Field>
          <Field label="Composante risque">{formatValue(scores.score_components?.risk)}</Field>
          <Field label="Composante valeur">{formatValue(scores.score_components?.value)}</Field>
          <Field label="Composante coût">{formatValue(scores.score_components?.cost)}</Field>
          <Field label="Empreinte des règles"><code title={data.rules_fingerprint}>{data.rules_fingerprint.slice(0, 12)}…</code></Field>
        </dl>
      </section>

      <OfferReasons title="Offres écartées" items={data.rejected_offers} empty="Aucune offre écartée pour ce client." />
      <OfferReasons title="Offres admissibles non retenues" items={data.not_selected} empty="Aucune autre offre admissible." />

      <section className="panel detail-section"><h2>Hypothèses</h2>
        <p>{data.assumption}</p>
      </section>

      <section className="panel detail-section"><h2>Justification et texte commercial</h2>
        {data.texte_commercial ? <>
          <h3 className="sub-heading">Justification (analyste)</h3><p>{data.justification}</p>
          <h3 className="sub-heading">Texte commercial (client)</h3><blockquote className="quote">{data.texte_commercial}</blockquote>
          <p className="card-meta">Rédigé par <Code value={data.llm_model} /> · prompt <Code value={data.prompt_version} /> · validé par schéma et contrôles.</p>
        </> : <p className="muted">Texte indisponible : la rédaction n’a pas abouti{data.status_reason ? ` (${REASON_LABELS[data.status_reason] || data.status_reason})` : ''}.</p>}
      </section>

      <section className="panel detail-section"><h2>Historique</h2>
        <div className="table-wrap"><table className="data-table">
          <thead><tr><th>Date</th><th>Événement</th><th>Version</th><th>Acteur</th></tr></thead>
          <tbody>{data.events.map((event, index) => <tr key={index}><td>{formatDate(event.created_at)}</td><td>{EVENT_LABELS[event.event_type] || event.event_type}{event.detail?.reasons && <small className="cell-note"><Codes values={event.detail.reasons} /></small>}</td><td>{event.proposal_version}</td><td>{event.actor}</td></tr>)}</tbody>
        </table></div>
      </section>
    </>}
  </div>
}
