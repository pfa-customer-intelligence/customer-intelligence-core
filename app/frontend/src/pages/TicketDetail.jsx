import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { addContactResult, fetchTicket, updateTicket } from '../api/client'
import { SOURCES, formatDate } from '../components/DataDisplay'
import { Code, DECISION_LABELS, Ident, PRIORITY_LABELS, PROPOSAL_STATUS, SimulatedBadge, TICKET_STATUS, amount, errorMessage, label } from '../components/ProposalDisplay'

const EVENT_LABELS = {
  ticket_created: 'Ticket créé après approbation',
  ticket_recovered: 'Reprise après interruption',
  ticket_updated: 'Ticket mis à jour',
  ticket_comment: 'Commentaire ajouté',
  contact_result_simulated: 'Résultat de contact simulé',
}

export default function TicketDetail() {
  const { ticketId } = useParams()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [owner, setOwner] = useState('')
  const [dueAt, setDueAt] = useState('')
  const [priority, setPriority] = useState('')
  const [status, setStatus] = useState('')
  const [updateComment, setUpdateComment] = useState('')
  const [resultComment, setResultComment] = useState('')
  const [outcome, setOutcome] = useState('')

  function load() {
    const controller = new AbortController()
    setError(null)
    fetchTicket(ticketId, controller.signal)
      .then(value => { if (!controller.signal.aborted) setData(value) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }

  useEffect(load, [ticketId])

  async function save(e) {
    e.preventDefault()
    setBusy(true); setError(null); setNotice(null)
    try {
      const updated = await updateTicket(ticketId, {
        owner: owner || undefined,
        due_at: dueAt ? new Date(dueAt).toISOString() : undefined,
        priority: priority || undefined,
        status: status || undefined,
        comment: updateComment || undefined,
      })
      setData(updated)
      setUpdateComment('')
      setNotice('Ticket mis à jour.')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function addResult(e) {
    e.preventDefault()
    if (!outcome) return
    setBusy(true); setError(null); setNotice(null)
    try {
      await addContactResult(ticketId, { outcome, comment: resultComment || undefined })
      setOutcome(''); setResultComment('')
      setNotice('Résultat de contact simulé enregistré.')
      load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return <div className="page">
    <Link className="data-link" to="/crm">← Retour au suivi CRM</Link>
    <h1>Ticket CRM</h1>
    {error && <div role="alert" className="alert error">{error}</div>}
    {notice && <div role="status" className="alert success">{notice}</div>}
    {!data && !error && <p role="status">Chargement du ticket…</p>}
    {data && <>
      <p className="muted"><Code value={data.ticket_id} /> · {SOURCES[data.source]} · <Ident value={data.customer_key} /></p>
      <section className="panel detail-section">
        <div className="panel-heading"><h2>{data.offer_label}</h2><span className="badge-row"><SimulatedBadge simulated={data.is_simulated} />{data.late && <span className="data-status proposal-a_reexaminer">En retard</span>}</span></div>
        <dl className="detail-grid">
          <div><dt>Offre</dt><dd><Code value={data.offer_id} /> (version {data.proposal_version})</dd></div>
          <div><dt>Coût engagé</dt><dd>{amount(data.budget_amount, data.amount_unit)}</dd></div>
          <div><dt>Responsable</dt><dd>{data.owner}</dd></div>
          <div><dt>Échéance</dt><dd>{formatDate(data.due_at)}</dd></div>
          <div><dt>Priorité</dt><dd>{label(PRIORITY_LABELS, data.priority)}</dd></div>
          <div><dt>Statut</dt><dd>{label(TICKET_STATUS, data.status)}</dd></div>
          <div><dt>Décision</dt><dd>{label(DECISION_LABELS, data.decision)} par {data.decided_by} le {formatDate(data.decided_at)}</dd></div>
          <div><dt>Proposition</dt><dd><Link className="data-link" to={`/proposals/${encodeURIComponent(data.proposal_id)}`}>{label(PROPOSAL_STATUS, data.proposal_status)}</Link></dd></div>
        </dl>
        {data.error_code && <div className="alert warning">Dernière reprise : {data.error_code}. Utilisez la reprise depuis la proposition si le ticket reste absent.</div>}
      </section>

      <section className="panel detail-section"><h2>Justification et texte commercial</h2>
        <h3>Justification (analyste)</h3><p>{data.justification}</p>
        <h3>Texte commercial (client)</h3><blockquote className="quote">{data.texte_commercial}</blockquote>
      </section>

      <section className="panel detail-section"><h2>Mettre à jour le suivi</h2>
        <form className="filters" onSubmit={save}>
          <label>Responsable<input value={owner} onChange={e => setOwner(e.target.value)} placeholder={data.owner} /></label>
          <label>Échéance<input type="datetime-local" value={dueAt} onChange={e => setDueAt(e.target.value)} /></label>
          <label>Priorité
            <select value={priority} onChange={e => setPriority(e.target.value)}>
              <option value="">Inchangée</option>
              {Object.entries(PRIORITY_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select>
          </label>
          <label>Statut
            <select value={status} onChange={e => setStatus(e.target.value)}>
              <option value="">Inchangé</option>
              {Object.entries(TICKET_STATUS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select>
          </label>
          <label>Commentaire<input value={updateComment} onChange={e => setUpdateComment(e.target.value)} /></label>
          <button className="btn-primary" type="submit" disabled={busy}>Enregistrer</button>
        </form>
      </section>

      <section className="panel detail-section"><h2>Résultats de contact simulés</h2>
        {data.results.length === 0 ? <p className="muted">Aucun résultat enregistré.</p> : <ul>
          {data.results.map(result => <li key={result.result_id}>
            <strong>{result.outcome}</strong> — {formatDate(result.created_at)} par {result.actor}
            {result.comment && <span> : {result.comment}</span>}
            {result.is_simulated && <SimulatedBadge simulated />}
          </li>)}
        </ul>}
        <form className="filters" onSubmit={addResult}>
          <label>Résultat<input value={outcome} onChange={e => setOutcome(e.target.value)} placeholder="contact_simule" /></label>
          <label>Commentaire<input value={resultComment} onChange={e => setResultComment(e.target.value)} /></label>
          <button className="btn-secondary" type="submit" disabled={busy || !outcome}>Ajouter un résultat simulé</button>
        </form>
      </section>

      <section className="panel detail-section"><h2>Historique</h2>
        <div className="table-wrap"><table className="data-table">
          <thead><tr><th>Date</th><th>Événement</th><th>Acteur</th><th>Détail</th></tr></thead>
          <tbody>{data.events.map((event, index) => <tr key={index}>
            <td>{formatDate(event.created_at)}</td>
            <td>{EVENT_LABELS[event.event_type] || event.event_type}</td>
            <td>{event.actor}</td>
            <td><Code value={JSON.stringify(event.detail)} /></td>
          </tr>)}</tbody>
        </table></div>
      </section>
    </>}
  </div>
}
