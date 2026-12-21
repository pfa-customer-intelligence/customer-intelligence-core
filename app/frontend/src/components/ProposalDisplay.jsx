import { Fragment } from 'react'

export const PROPOSAL_STATUS = {
  preparee: 'Préparée',
  en_attente: 'En attente',
  approuvee: 'Approuvée',
  refusee: 'Refusée',
  a_reexaminer: 'À réexaminer',
}

export const DECISION_LABELS = {
  approuvee: 'Approuvée',
  refusee: 'Refusée',
  a_reexaminer: 'Réexamen demandé',
  approved: 'Approuvée',
  refused: 'Refusée',
  review_requested: 'Réexamen demandé',
}

export const TICKET_STATUS = {
  ouvert: 'Ouvert',
  en_cours: 'En cours',
  clos: 'Clos',
}

export const PRIORITY_LABELS = {
  basse: 'Basse',
  moyenne: 'Moyenne',
  haute: 'Haute',
}

export function label(labels, value) {
  return labels[value] || show(value)
}

const TEXT_FIELDS = { justification: 'la justification', texte_commercial: 'le texte commercial' }
const TEXT_ISSUES = {
  invalid_schema: () => 'Justification (40 à 1 500 caractères) et texte commercial (20 à 1 000 caractères) sont obligatoires.',
  unknown_number: field => `Un nombre de ${field} ne figure pas dans les données de la proposition.`,
  promise: field => `${field[0].toUpperCase()}${field.slice(1)} contient une promesse d’effet (garantie, certitude…).`,
  decision_claim: field => `${field[0].toUpperCase()}${field.slice(1)} annonce une décision (approbation, ticket, budget engagé…).`,
  currency: field => `${field[0].toUpperCase()}${field.slice(1)} mentionne une devise : les montants restent dans l’unité de la source.`,
  internal_term_in_customer_text: () => 'Le texte commercial contient un terme interne (churn, score, segment, risque, coût…).',
  missing_simulated_assumption: () => 'La justification doit mentionner l’hypothèse simulée.',
  lift_in_customer_text: () => 'Le texte commercial ne doit pas citer le gain de rétention hypothétique.',
}

// Motifs de rejet du texte (codes séparés par des virgules) en phrases françaises.
export function textIssues(message) {
  return String(message || '').split(',').filter(Boolean).map(issue => {
    const [code, field] = issue.split(':')
    const describe = TEXT_ISSUES[code]
    return describe ? describe(TEXT_FIELDS[field] || 'le texte') : issue
  })
}

export const REASON_LABELS = {
  llm_unavailable: 'Service LLM local injoignable',
  llm_timeout: 'Service LLM local trop lent',
  llm_error: 'Réponse LLM inexploitable',
  invalid_llm_output: 'Texte rédigé invalide après toutes les tentatives',
  context_limit: 'Limite de contexte dépassée',
  checks_failed: 'Contrôles métier non satisfaits',
  step_limit: "Limite d'étapes atteinte",
  time_limit: 'Limite de durée atteinte',
  internal_error: 'Exécution interrompue',
}

export function show(value) {
  return value === null || value === undefined || value === '' ? 'Indisponible' : value
}

// Identifiant client : jamais coupé.
export function Ident({ value }) {
  return <span className="ident">{show(value)}</span>
}

// Code technique (segment, offre, version, motif) : coupure possible seulement après « _ », jamais dans un mot.
export function Code({ value }) {
  if (value === null || value === undefined || value === '') return 'Indisponible'
  const parts = String(value).split('_')
  return <span className="tech-code" title={String(value)}>{parts.map((part, index) => <Fragment key={index}>
    <span>{index < parts.length - 1 ? `${part}_` : part}</span>{index < parts.length - 1 && <wbr />}
  </Fragment>)}</span>
}

// Liste de codes séparés par des virgules.
export function Codes({ values }) {
  return values.map((value, index) => <Fragment key={index}>{index > 0 && ', '}<Code value={value} /></Fragment>)
}

export function amount(value, unit) {
  if (value === null || value === undefined) return 'Indisponible'
  const formatted = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(value)
  return unit === 'source' ? `${formatted} (unité de la source)` : `${formatted} ${unit || ''}`.trim()
}

export function ratio(value) {
  if (value === null || value === undefined) return 'Indisponible'
  return new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 2 }).format(value)
}

export function StatusBadge({ status }) {
  return <span className={`data-status proposal-${status}`}>{PROPOSAL_STATUS[status] || status}</span>
}

export function SimulatedBadge({ simulated }) {
  return simulated ? <span className="data-status simulated" title="Données de démonstration ou synthétiques (DAT-02)">Simulé</span> : null
}

export function errorMessage(err) {
  if (err.status === 403) return "Accès refusé : votre rôle ou votre périmètre de données ne permet pas cette consultation."
  if (err.status === 404) return 'Ressource introuvable ou hors de votre périmètre.'
  if (err.code === 'invalid_proposal_text') return `Texte refusé par la validation : ${textIssues(err.message).join(' ')}`
  if (err.code === 'validation_error') return 'Saisie invalide : vérifiez les champs obligatoires et leur longueur.'
  if (err.status === 409) return err.message || 'Conflit : rechargez la ressource avant de réessayer.'
  if (err.status === 503) return 'Base applicative indisponible. Réessayez plus tard.'
  return err.message || 'Erreur lors du chargement.'
}
