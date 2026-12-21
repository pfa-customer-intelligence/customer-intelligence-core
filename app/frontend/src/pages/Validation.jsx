import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { decideProposal, fetchBudget, fetchProposals, fetchTickets, setBudget } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, scopedSources, formatDate } from '../components/DataDisplay'
import { Code, DECISION_LABELS, Ident, PRIORITY_LABELS, SimulatedBadge, StatusBadge, TICKET_STATUS, amount, errorMessage, label } from '../components/ProposalDisplay'

const DECISIONS = [
  { value: 'approuvee', label: 'Approuver' },
  { value: 'refusee', label: 'Refuser' },
  { value: 'a_reexaminer', label: 'Demander un réexamen' },
]

export default function Validation() {
  const { profile } = useAuth()
  const allowed = useMemo(() => scopedSources(profile), [profile])
  const [params, setParams] = useSearchParams()
  const [source, setSource] = useState(params.get('source') || allowed[0] || '')
  const [status, setStatus] = useState(params.get('status') || 'en_attente')
  const [proposals, setProposals] = useState(null)
  const [tickets, setTickets] = useState(null)
  const [budget, setBudgetState] = useState(null)
  const [cap, setCap] = useState('')
  const [reasons, setReasons] = useState({})
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const current = params.toString()

  function refresh(signal) {
    setLoading(true)
    setError(null)
    Promise.all([
      fetchProposals({ source: source || undefined, status: status || undefined, page_size: 100 }, signal),
      fetchTickets({ source: source || undefined, page_size: 10 }, signal),
    ])
      .then(([proposalPage, ticketPage]) => {
        if (signal?.aborted) return
        setProposals(proposalPage)
        setTickets(ticketPage)
      })
      .catch(err => { if (!signal?.aborted) setError(errorMessage(err)) })
      .finally(() => { if (!signal?.aborted) setLoading(false) })
  }

  useEffect(() => {
    const controller = new AbortController()
    refresh(controller.signal)
    return () => controller.abort()
  }, [current, source, status])

  function loadBudget(budgetSource, signal) {
    if (!budgetSource) { setBudgetState(null); return }
    fetchBudget(budgetSource, signal)
      .then(data => { if (!signal?.aborted) { setBudgetState(data); setCap(data.cap_amount ?? '') } })
      .catch(() => { if (!signal?.aborted) setBudgetState(null) })
  }

  useEffect(() => {
    const controller = new AbortController()
    loadBudget(source, controller.signal)
    return () => controller.abort()
  }, [source])

  function setReasonFor(proposalId, value) {
    setReasons(current => ({ ...current, [proposalId]: value }))
  }

  function apply(e) {
    e.preventDefault()
    setParams({ ...(source && { source }), ...(status && { status }) })
  }

  async function decide(proposal, decision) {
    setBusy(true); setError(null); setNotice(null)
    try {
      const result = await decideProposal(proposal.proposal_id, {
        decision, proposal_version: proposal.proposal_version, reason: reasons[proposal.proposal_id] || null,
      })
      setNotice(decision === 'approuvee'
        ? `Proposition approuvée. Ticket ${result.ticket_id || 'en cours de création'} — budget engagé : ${amount(result.budget_amount, result.amount_unit)}.`
        : `Décision enregistrée : ${label(DECISION_LABELS, result.decision)}. Aucun ticket ni engagement budgétaire.`)
      setReasons(current => {
        const { [proposal.proposal_id]: _done, ...others } = current
        return others
      })
      refresh()
      loadBudget(source)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function saveCap(e) {
    e.preventDefault()
    if (!source || cap === '') return
    setBusy(true); setError(null); setNotice(null)
    try {
      await setBudget(source, Number(cap))
      const data = await fetchBudget(source)
      setBudgetState(data)
      setNotice(`Plafond ${SOURCES[source]} enregistré : ${amount(data.cap_amount, data.amount_unit)}.`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return <div className="page">
    <h1>Validation manager et CRM</h1>
    <p className="muted">Approuver, refuser ou demander un réexamen, contrôler le budget de la source et suivre les tickets. Aucun contact client n’est effectué.</p>

    <form className="filters" onSubmit={apply}>
      <label>Source
        <select value={source} onChange={e => setSource(e.target.value)}>
          <option value="">Toutes (selon scopes)</option>
          {allowed.map(key => <option key={key} value={key}>{SOURCES[key]}</option>)}
        </select>
      </label>
      <label>Statut
        <select value={status} onChange={e => setStatus(e.target.value)}>
          <option value="">Tous</option>
          <option value="en_attente">En attente</option>
          <option value="a_reexaminer">À réexaminer</option>
          <option value="approuvee">Approuvée</option>
          <option value="refusee">Refusée</option>
        </select>
      </label>
      <button className="btn-primary" type="submit" disabled={loading}>Filtrer</button>
    </form>

    {error && <div role="alert" className="alert error">{error}</div>}
    {notice && <div role="status" className="alert success">{notice}</div>}

    {source && <section className="panel detail-section">
      <h2>Budget {SOURCES[source]}</h2>
      {budget ? <dl className="detail-grid">
        <div><dt>Plafond</dt><dd>{budget.cap_amount === null ? 'Non défini' : amount(budget.cap_amount, budget.amount_unit)}</dd></div>
        <div><dt>Engagé</dt><dd>{amount(budget.engaged, budget.amount_unit)}</dd></div>
        <div><dt>Restant</dt><dd>{budget.remaining === null ? 'Indisponible' : amount(budget.remaining, budget.amount_unit)}</dd></div>
      </dl> : <p className="muted">Budget indisponible pour cette source.</p>}
      <form className="filters" onSubmit={saveCap}>
        <label>Plafond (unité de la source)
          <input type="number" min="0" step="0.01" value={cap} onChange={e => setCap(e.target.value)} />
        </label>
        <button className="btn-secondary" type="submit" disabled={busy || cap === ''}>Enregistrer le plafond</button>
      </form>
    </section>}

    <section className="panel detail-section">
      <div className="panel-heading"><h2>Propositions à décider</h2><span>{proposals?.meta?.total ?? 0} proposition(s)</span></div>
      {loading && <p role="status">Chargement…</p>}
      {proposals && proposals.items.length === 0 && <p className="muted">Aucune proposition pour ces filtres.</p>}
      {proposals && proposals.items.length > 0 && <div className="table-wrap"><table className="data-table">
        <thead><tr><th>Client</th><th>Offre</th><th>Coût</th><th>Statut</th><th>Données</th><th>Version</th><th>Décision</th></tr></thead>
        <tbody>{proposals.items.map(item => <tr key={item.proposal_id}>
          <td><Link className="data-link" to={`/proposals/${encodeURIComponent(item.proposal_id)}`}>{<Ident value={item.customer_key} />}</Link></td>
          <td>{item.offer_label}</td>
          <td>{amount(item.cost, item.amount_unit)}</td>
          <td><StatusBadge status={item.status} /></td>
          <td><SimulatedBadge simulated={item.is_simulated} /></td>
          <td>{item.proposal_version}</td>
          <td>{item.status === 'en_attente' ? <div className="decision-actions">
            <input aria-label={`Motif ${item.customer_key}`} placeholder="Motif (optionnel)" value={reasons[item.proposal_id] || ''}
              onChange={e => setReasonFor(item.proposal_id, e.target.value)} />
            {DECISIONS.map(decision => <button key={decision.value} className="btn-secondary"
              disabled={busy} onClick={() => decide(item, decision.value)}>{decision.label}</button>)}
          </div> : <span className="muted">Décision enregistrée</span>}</td>
        </tr>)}</tbody>
      </table></div>}
    </section>

    <section className="panel detail-section">
      <div className="panel-heading"><h2>Tickets CRM récents</h2><Link className="data-link" to="/crm">Voir tous les tickets</Link></div>
      {tickets && tickets.items.length === 0 && <p className="muted">Aucun ticket.</p>}
      {tickets && tickets.items.length > 0 && <div className="table-wrap"><table className="data-table">
        <thead><tr><th>Ticket</th><th>Client</th><th>Offre</th><th>Responsable</th><th>Échéance</th><th>Priorité</th><th>Statut</th></tr></thead>
        <tbody>{tickets.items.map(ticket => <tr key={ticket.ticket_id}>
          <td><Link className="data-link" to={`/crm/tickets/${encodeURIComponent(ticket.ticket_id)}`}><Code value={ticket.ticket_id.slice(0, 8)} /></Link></td>
          <td><Ident value={ticket.customer} /></td>
          <td>{ticket.offer_label}</td>
          <td>{ticket.owner}</td>
          <td>{formatDate(ticket.due_at)}{ticket.late && <small className="cell-note">En retard</small>}</td>
          <td>{label(PRIORITY_LABELS, ticket.priority)}</td>
          <td>{label(TICKET_STATUS, ticket.status)}</td>
        </tr>)}</tbody>
      </table></div>}
    </section>
  </div>
}
