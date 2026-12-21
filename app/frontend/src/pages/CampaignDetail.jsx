import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { attachProposalToCampaign, fetchCampaign, fetchCampaignProposals, fetchCampaignTargeting, simulateCampaign, updateCampaign } from '../api/client'
import { SOURCES, formatDate } from '../components/DataDisplay'
import { CAMPAIGN_STATUS as STATUS_LABELS, OfferChoices, describeCampaignEvent, fromLocalInput, toLocalInput } from '../components/CampaignDisplay'
import { Code, Ident, SimulatedBadge, StatusBadge, amount, errorMessage } from '../components/ProposalDisplay'

export default function CampaignDetail() {
  const { campaignId } = useParams()
  const [data, setData] = useState(null)
  const [targeting, setTargeting] = useState(null)
  const [proposals, setProposals] = useState(null)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [budget, setBudget] = useState('')
  const [startsAt, setStartsAt] = useState('')
  const [endsAt, setEndsAt] = useState('')
  const [owner, setOwner] = useState('')
  const [offers, setOffers] = useState([])
  const [initialDates, setInitialDates] = useState({ startsAt: '', endsAt: '' })

  function syncForm(campaign) {
    const dates = { startsAt: toLocalInput(campaign.starts_at), endsAt: toLocalInput(campaign.ends_at) }
    setInitialDates(dates)
    setStartsAt(dates.startsAt)
    setEndsAt(dates.endsAt)
    setBudget(String(campaign.budget_amount))
    setOwner(campaign.owner || campaign.created_by)
    setOffers(campaign.eligible_offers || [])
  }

  function load(resetForm = false) {
    const controller = new AbortController()
    setError(null)
    Promise.all([
      fetchCampaign(campaignId, controller.signal),
      fetchCampaignTargeting(campaignId, controller.signal),
      fetchCampaignProposals(campaignId, { page_size: 100 }, controller.signal),
    ])
      .then(([campaign, target, proposalPage]) => {
        if (controller.signal.aborted) return
        setData(campaign)
        setTargeting(target)
        setProposals(proposalPage)
        if (resetForm) syncForm(campaign)
      })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }

  useEffect(() => load(true), [campaignId])

  async function save(e) {
    e.preventDefault()
    setBusy(true); setError(null); setNotice(null)
    try {
      const draft = data.status === 'brouillon'
      const currentOffers = data.eligible_offers || []
      const offersChanged = offers.length !== currentOffers.length || offers.some(offer => !currentOffers.includes(offer))
      // Seuls les champs modifiés sont envoyés : une date inchangée reste identique, quel que soit le fuseau ; un champ vidé l'efface.
      const updated = await updateCampaign(campaignId, {
        status: status || undefined,
        budget_amount: budget === '' || Number(budget) === Number(data.budget_amount) ? undefined : Number(budget),
        starts_at: draft && startsAt !== initialDates.startsAt ? fromLocalInput(startsAt) : undefined,
        ends_at: draft && endsAt !== initialDates.endsAt ? fromLocalInput(endsAt) : undefined,
        owner: owner && owner !== (data.owner || data.created_by) ? owner : undefined,
        offers: draft && offersChanged ? offers : undefined,
      })
      setData(updated)
      setStatus('')
      setNotice('Campagne mise à jour.')
      load(true)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  async function attach(proposalId) {
    setBusy(true); setError(null); setNotice(null)
    try {
      await attachProposalToCampaign(campaignId, proposalId)
      setNotice('Proposition associée à la campagne.')
      load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const metrics = data?.metrics || {}
  const snapshot = data?.events.find(event => event.detail.targeting_snapshot)?.detail.targeting_snapshot

  async function simulate() {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const result = await simulateCampaign(campaignId)
      setNotice(`Simulation : ${result.proposal_count} proposition(s), coût indicatif ${amount(result.indicative_cost, result.amount_unit)}.`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }
  return <div className="page">
    <Link className="data-link" to="/campaigns">← Retour aux campagnes</Link>
    <h1>Campagne</h1>
    {error && <div role="alert" className="alert error">{error}</div>}
    {notice && <div role="status" className="alert success">{notice}</div>}
    {!data && !error && <p role="status">Chargement de la campagne…</p>}
    {data && <>
      <p className="muted">{SOURCES[data.source]} · segment <Code value={data.segment} /> · créée par {data.created_by} le {formatDate(data.created_at)}</p>
      <section className="panel detail-section">
        <div className="panel-heading"><h2>{data.name}</h2><span className="badge-row"><span className="data-status">{STATUS_LABELS[data.status] || data.status}</span></span></div>
        <dl className="detail-grid">
          <div><dt>Budget</dt><dd>{amount(data.budget_amount, data.amount_unit)}</dd></div>
          <div><dt>Engagé</dt><dd>{amount(metrics.engaged, metrics.amount_unit)}</dd></div>
          <div><dt>Restant</dt><dd>{amount(metrics.remaining, metrics.amount_unit)}</dd></div>
          <div><dt>Propositions</dt><dd>{metrics.proposals} ({metrics.approved} approuvée(s), {metrics.refused} refusée(s), {metrics.review} à réexaminer)</dd></div>
          <div><dt>Propositions ciblables</dt><dd>{targeting?.count ?? 0}</dd></div>
          <div><dt>Responsable</dt><dd>{data.owner || data.created_by}</dd></div>
          <div><dt>Période</dt><dd>{data.starts_at ? formatDate(data.starts_at) : 'Sans début'} – {data.ends_at ? formatDate(data.ends_at) : 'Sans fin'}</dd></div>
          <div><dt>Offres admises</dt><dd>{(data.eligible_offers || []).join(', ') || 'Toutes les offres admissibles de la source'}</dd></div>
          {snapshot && <div><dt>Instantané v{snapshot.version}</dt>
            <dd>{snapshot.proposals.length} proposition(s), {formatDate(snapshot.captured_at)}</dd></div>}
        </dl>
        <form className="filters" onSubmit={save}>
          <label>Statut
            <select value={status} onChange={e => setStatus(e.target.value)}>
              <option value="">Inchangé</option>
              {Object.entries(STATUS_LABELS)
                .filter(([value]) => value === data.status || (data.status === 'brouillon' && value === 'active') ||
                  (data.status !== 'cloturee' && value === 'cloturee'))
                .map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label>Début<input type="datetime-local" value={startsAt} disabled={data.status !== 'brouillon'} onChange={e => setStartsAt(e.target.value)} /></label>
          <label>Fin<input type="datetime-local" value={endsAt} disabled={data.status !== 'brouillon'} onChange={e => setEndsAt(e.target.value)} /></label>
          <label>Responsable<input value={owner} onChange={e => setOwner(e.target.value)} maxLength={200} /></label>
          <OfferChoices source={data.source} selected={offers} onChange={setOffers} disabled={data.status !== 'brouillon'} />
          <label>Budget (unité de la source)
            <input type="number" min="0" step="0.01" value={budget} onChange={e => setBudget(e.target.value)} />
          </label>
          <button className="btn-secondary" type="submit" disabled={busy}>Enregistrer</button>
        </form>
        <button className="btn-secondary" type="button" onClick={simulate} disabled={busy}>Simuler le coût</button>
      </section>

      {metrics.contact_results && <section className="panel detail-section">
        <h2>Résultats de contact simulés</h2>
        <p>Du {formatDate(metrics.contact_results.from)} au {formatDate(metrics.contact_results.through)}. Source : CRM interne.</p>
        <ul>{metrics.by_offer.map(item => <li key={`${item.offer_id}:${item.offer_version}:${item.segment}`}>
          {item.offer_id} ({item.offer_version}), segment {item.segment} : {item.tickets_with_simulated_result} sur {item.tickets} tickets
        </li>)}</ul>
      </section>}
      <section className="panel detail-section"><h2>Clients ciblés</h2>
        {targeting && targeting.customers.length === 0 && <p className="muted">Aucun client de ce segment n’a de proposition préparée.</p>}
        {targeting && targeting.customers.length > 0 && <div className="table-wrap"><table className="data-table">
          <thead><tr><th>Client</th><th>Offre proposée</th><th>Coût</th><th>Statut</th><th>Données</th><th>Association</th></tr></thead>
          <tbody>{targeting.customers.map(customer => <tr key={customer.proposal_id}>
            <td><Ident value={customer.customer_key} /></td>
            <td>{customer.offer_label}</td>
            <td>{amount(customer.cost, customer.amount_unit)}</td>
            <td><StatusBadge status={customer.status} /></td>
            <td><SimulatedBadge simulated={customer.is_simulated} /></td>
            <td>{customer.campaign_id === campaignId ? 'Associée' :
              data.status !== 'cloturee' && (data.status === 'brouillon' ||
                snapshot?.proposals.some(row => row.proposal_id === customer.proposal_id &&
                  row.proposal_version === customer.proposal_version)) ?
                <button className="btn-secondary" type="button" disabled={busy}
                  onClick={() => attach(customer.proposal_id)}>Associer</button> : 'Indisponible'}</td>
          </tr>)}</tbody>
        </table></div>}
      </section>

      <section className="panel detail-section"><h2>Propositions de la campagne</h2>
        {proposals && proposals.items.length === 0 && <p className="muted">Aucune proposition associée.</p>}
        {proposals && proposals.items.length > 0 && <div className="table-wrap"><table className="data-table">
          <thead><tr><th>Client</th><th>Offre</th><th>Coût</th><th>Statut</th><th>Version</th><th>Créée le</th></tr></thead>
          <tbody>{proposals.items.map(proposal => <tr key={proposal.proposal_id}>
            <td><Link className="data-link" to={`/proposals/${encodeURIComponent(proposal.proposal_id)}`}><Ident value={proposal.customer_key} /></Link></td>
            <td>{proposal.offer_label}</td>
            <td>{amount(proposal.cost, proposal.amount_unit)}</td>
            <td><StatusBadge status={proposal.status} /></td>
            <td>{proposal.proposal_version}</td>
            <td>{formatDate(proposal.created_at)}</td>
          </tr>)}</tbody>
        </table></div>}
      </section>

      <section className="panel detail-section"><h2>Historique</h2>
        <div className="table-wrap"><table className="data-table">
          <thead><tr><th>Date</th><th>Événement</th><th>Acteur</th></tr></thead>
          <tbody>{data.events.map((event, index) => <tr key={index}>
            <td>{formatDate(event.created_at)}</td>
            <td>{describeCampaignEvent(event)}</td>
            <td>{event.actor}</td>
          </tr>)}</tbody>
        </table></div>
      </section>
    </>}
  </div>
}
