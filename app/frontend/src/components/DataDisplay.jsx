export const SOURCES = { telco: 'Telco', kkbox: 'KKBox', amex: 'AmEx', bank: 'Bank (TTRS)' }

export function scopedSources(profile) {
  const scopes = profile?.scopes || []
  return Object.keys(SOURCES).filter(source => scopes.includes('*') || scopes.includes(`source:${source}`))
}

export function labelOrigin(origin) {
  return { observed: 'Observée', synthetic: 'Synthétique', replayed: 'Rejouée' }[origin] || 'Non renseignée'
}

const UNITS = { source: 'unités source', 'unité source': 'unités source' }

export function formatValue(value, unit) {
  if (value === null || value === undefined || value === '') return 'Non disponible'
  if (typeof value !== 'number') return String(value)
  if (unit === 'ratio') return new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 2 }).format(value)
  const formatted = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(value)
  if (!unit || unit === 'count') return formatted
  return `${formatted} ${UNITS[unit] || unit}`
}

const REASONS = {
  payment_code_not_documented: 'le sens du code de paiement n’est pas documenté par la source',
  incomplete_window: 'la fenêtre d’observation est incomplète',
  cutoff_outside_coverage: 'la date de référence est hors de la couverture des données',
  different_publication: 'le résultat appartient à un autre lot',
  result_missing: 'le modèle n’a pas donné de résultat',
  no_margin_rate: 'aucun taux de marge n’est fourni',
  already_churned: 'le client est déjà parti',
  departed_before: 'l’abonné est parti avant la date de référence',
  invalid_tenure: 'l’ancienneté est inconnue ou invalide',
  invalid_revenue: 'le revenu est inconnu ou invalide',
  expiration_outside_horizon: 'l’abonnement n’expire pas dans la période étudiée',
  horizon_beyond_follow_up: 'l’horizon dépasse la durée suivie',
  no_churn_score: 'le client n’a pas de score de churn',
  no_clv: 'le client n’a pas de CLV',
  operations_at_least_threshold: 'le nombre d’opérations sur 30 jours atteint le seuil',
  operations_below_threshold: 'le nombre d’opérations sur 30 jours reste sous le seuil',
  no_operation_in_window: 'aucune opération sur 30 jours',
}

// Un motif inconnu reste affiché tel quel : il ne doit jamais disparaître.
export function formatReason(reason) {
  const [code, detail] = String(reason).replace(/^clv_unavailable:/, 'no_clv:').split(':')
  return [code, detail].filter(Boolean).map(part => REASONS[part] || part).join(' : ')
}

export function formatDate(value) {
  if (!value) return 'Non disponible'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('fr-FR', { timeZone: 'UTC', dateStyle: 'medium' }).format(date)
}

export function Status({ status }) {
  return <span className={`data-status ${status}`}>{({ available: 'Disponible', stale: 'Périmée / historique', unavailable: 'Indisponible', undated_snapshot: 'Sans historique daté' })[status] || status}</span>
}
