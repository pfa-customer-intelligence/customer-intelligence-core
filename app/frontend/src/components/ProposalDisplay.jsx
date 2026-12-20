export const PROPOSAL_STATUS = { preparee: 'Préparée', en_attente: 'En attente de décision' }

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
  if (err.status === 404) return 'Proposition introuvable ou hors de votre périmètre.'
  if (err.status === 503) return 'Base applicative indisponible. Réessayez plus tard.'
  return err.message || 'Erreur lors du chargement.'
}
