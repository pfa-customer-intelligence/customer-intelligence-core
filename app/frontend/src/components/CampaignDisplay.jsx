import { useEffect, useState } from 'react'
import { fetchCampaignOffers } from '../api/client'
import { SOURCES, formatDate } from './DataDisplay'
import { amount, errorMessage } from './ProposalDisplay'

export const CAMPAIGN_STATUS = { brouillon: 'Brouillon', active: 'Active', cloturee: 'Clôturée' }

const pad = value => String(value).padStart(2, '0')

// Date ISO (UTC ou avec décalage) → valeur d'un champ datetime-local dans le fuseau du navigateur.
export function toLocalInput(value) {
  if (!value) return ''
  const text = String(value)
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(text) ? text : `${text}Z`)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

// Valeur datetime-local (heure locale) → ISO UTC, ou null si le champ est vide.
export function fromLocalInput(value) {
  return value ? new Date(value).toISOString() : null
}

// Cases à cocher des offres du catalogue T16 disponibles pour la source.
export function OfferChoices({ source, selected, onChange, disabled }) {
  const [offers, setOffers] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    if (!source) { setOffers([]); return }
    const controller = new AbortController()
    setOffers(null); setError(null)
    fetchCampaignOffers(source, controller.signal)
      .then(data => { if (!controller.signal.aborted) setOffers(data.items) })
      .catch(err => { if (!controller.signal.aborted) setError(errorMessage(err)) })
    return () => controller.abort()
  }, [source])

  function toggle(offerId, checked) {
    onChange(checked ? [...selected, offerId] : selected.filter(value => value !== offerId))
  }

  return <fieldset className="offer-choices" disabled={disabled}>
    <legend>Offres admises</legend>
    {error && <span className="field-hint">{error}</span>}
    {!offers && !error && <span className="muted">Chargement des offres…</span>}
    {offers && offers.length === 0 && <span className="muted">Aucune offre de rétention pour cette source.</span>}
    {offers && offers.map(offer => <label key={offer.offer_id} className="checkbox-label">
      <input type="checkbox" checked={selected.includes(offer.offer_id)}
        onChange={e => toggle(offer.offer_id, e.target.checked)} />
      <span>{offer.label} <small className="muted">· coût {amount(offer.cost, offer.amount_unit)}</small></span>
    </label>)}
    <small className="muted">Aucune case cochée : toutes les offres admissibles de la source.</small>
  </fieldset>
}

// Une phrase française par événement de campagne, sans JSON brut.
export function describeCampaignEvent(event) {
  const detail = event.detail || {}
  if (event.event_type === 'campaign_created') {
    return `Campagne « ${detail.name} » créée pour ${SOURCES[detail.source] || detail.source}, segment ${detail.segment}, budget ${amount(detail.budget_amount, 'source')}.`
  }
  if (event.event_type === 'proposal_attached') {
    return `Proposition ${String(detail.proposal_id || '').slice(0, 8)} associée à la campagne.`
  }
  if (event.event_type !== 'campaign_updated') return event.event_type
  const changes = []
  if ('name' in detail) changes.push(`nom « ${detail.name} »`)
  if ('status' in detail) changes.push(`statut ${CAMPAIGN_STATUS[detail.status] || detail.status}`)
  if ('segment' in detail) changes.push(`segment ${detail.segment}`)
  if ('budget_amount' in detail) changes.push(`budget ${amount(detail.budget_amount, 'source')}`)
  if ('starts_at' in detail) changes.push(detail.starts_at ? `début le ${formatDate(detail.starts_at)}` : 'date de début effacée')
  if ('ends_at' in detail) changes.push(detail.ends_at ? `fin le ${formatDate(detail.ends_at)}` : 'date de fin effacée')
  if ('owner' in detail) changes.push(`responsable ${detail.owner}`)
  if ('eligible_offers' in detail) {
    changes.push(detail.eligible_offers.length ? `offres admises : ${detail.eligible_offers.join(', ')}` : 'toutes les offres de la source admises')
  }
  let sentence = changes.length ? `Campagne mise à jour : ${changes.join(', ')}.` : 'Campagne enregistrée sans modification.'
  const snapshot = detail.targeting_snapshot
  if (snapshot) {
    sentence += ` Instantané de ciblage figé : ${snapshot.proposals.length} proposition(s) le ${formatDate(snapshot.captured_at)}.`
  }
  return sentence
}
