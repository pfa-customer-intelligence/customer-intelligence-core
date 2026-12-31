import { SOURCES, formatDate, formatValue } from './DataDisplay'
import { CARD_STYLES } from './three/cardStyles'

// Indicateur Gold qui porte le taux de chaque carte ; la banque utilise ses segments d'activité.
const RATE_INDICATORS = { telco: 'telco_churn_rate', kkbox: 'kkbox_churn_rate', amex: 'amex_default_rate' }
const INACTIVE_SEGMENT = 'no_recent_activity'
const BANK_SEGMENT_LABELS = { frequent: 'Fréquente', occasional: 'Occasionnelle', no_recent_activity: 'Aucune', no_history: 'Sans historique' }
export const RISK_VALUE_SEGMENT_LABELS = {
  high_risk_high_value: 'Risque fort, valeur forte', high_risk_low_value: 'Risque fort, valeur faible',
  low_risk_high_value: 'Risque faible, valeur forte', low_risk_low_value: 'Risque faible, valeur faible', unscored: 'Sans score',
}
// Libellé complet, hors de la carte ; un segment déjà en français (Telco) est rendu tel quel.
const ACTIVITY_SEGMENT_LABELS = { frequent: 'Activité fréquente', occasional: 'Activité occasionnelle', no_recent_activity: 'Aucune activité récente', no_history: 'Sans historique' }
export function segmentName(label) {
  return RISK_VALUE_SEGMENT_LABELS[label] || ACTIVITY_SEGMENT_LABELS[label] || label
}
const SEGMENT_LABELS = { bank: BANK_SEGMENT_LABELS, kkbox: RISK_VALUE_SEGMENT_LABELS, telco: RISK_VALUE_SEGMENT_LABELS }
// Telco publie deux découpages : une carte n'en montre qu'un, sinon chaque client compterait deux fois.
const BREAKDOWN_KINDS = { bank: 'segment', telco: 'risk_value_segment', kkbox: 'risk_value_segment' }
const CATEGORY_UNIT = 'catégorie'
const MAX_ROWS = 3

const WORDS = {
  telco: { lost: 'partis', headline: ['client est parti.', 'clients sont partis.'], text: (rate, population) => `${rate} des ${population} clients télécom observés ont quitté l’opérateur.` },
  kkbox: { lost: 'partis', headline: ['abonné est parti.', 'abonnés sont partis.'], text: (rate, population) => `${rate} des ${population} abonnés dont le renouvellement est connu n’ont pas renouvelé leur abonnement.` },
  amex: { lost: 'en défaut', headline: ['carte est en défaut.', 'cartes sont en défaut.'], text: (rate, population, horizon) => `${rate} des ${population} clients observés sont en défaut de paiement${horizon ? ` à ${horizon}` : ''}.` },
  bank: { lost: 'inactifs', headline: ['client ne bouge plus.', 'clients ne bougent plus.'], text: (rate, population, horizon) => `${rate} des ${population} clients n’ont fait aucune opération${horizon ? ` sur une fenêtre de ${horizon}` : ' récente'}.` },
}

const MISSING_REASONS = {
  loading: 'Calcul des indicateurs…',
  request_failed: 'Les indicateurs n’ont pas pu être chargés.',
  filtered_out: 'Cette source est exclue par le filtre appliqué.',
  no_batch: 'Aucun lot publié pour cette source.',
  publication_outside_period: 'La publication est hors de la période choisie.',
  period_unavailable: 'Période non disponible pour ce volume. Affichez toute la couverture pour voir cette source.',
  no_segment: 'Aucun segment d’activité publié pour ce lot et cette période.',
}

export const RATE_MISSING = 'Taux non disponible'

export function percent(value) {
  return new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 1 }).format(value)
}

function isRate(value) {
  return typeof value === 'number' && value >= 0 && value <= 1
}

function categoryRows(report, kind) {
  return report.models.filter(row => row.unit === CATEGORY_UNIT && (!kind || row.kind === kind) && typeof row.value === 'number')
}

function bankRate(report) {
  const segments = categoryRows(report, 'segment')
  const inactive = segments.filter(row => row.label === INACTIVE_SEGMENT)
  const total = segments.reduce((sum, row) => sum + row.value, 0)
  if (!inactive.length || !total) return { value: null, reason: 'no_segment' }
  const lost = inactive.reduce((sum, row) => sum + row.value, 0)
  return {
    value: lost / total, lost, denominator: total, status: inactive.some(row => row.status === 'stale') ? 'stale' : inactive[0].status,
    title: 'Part des clients sans activité récente', horizon: inactive[0].horizon, reference: inactive[0].reference_end, basis: 'model',
  }
}

/** Taux d'une source, ou `value: null` avec un motif : une donnée absente n'est jamais ramenée à 0. */
export function sourceRate(source, report) {
  if (!report.batch_id) return { value: null, reason: 'no_batch' }
  if (report.reason) return { value: null, reason: report.reason }
  if (source === 'bank') return bankRate(report)
  const metric = report.indicators.find(row => row.indicator_id === RATE_INDICATORS[source])
  if (!metric || metric.status === 'unavailable' || !isRate(metric.value)) return { value: null, reason: metric?.reason }
  return {
    value: metric.value, lost: typeof metric.denominator === 'number' ? Math.round(metric.value * metric.denominator) : null,
    denominator: metric.denominator, status: metric.status, title: metric.title, horizon: metric.horizon,
    reference: metric.reference_end, basis: metric.basis,
  }
}

// Libellé inconnu : code technique rendu lisible plutôt qu'affiché brut.
function segmentLabel(source, code) {
  const text = SEGMENT_LABELS[source]?.[code] || String(code).replaceAll('_', ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

function breakdown(source, report, rate) {
  if (source === 'amex') {
    if (rate.value === null) return null
    return { title: 'Paiement des relevés', rows: [{ label: 'Sans défaut', share: 1 - rate.value }, { label: 'En défaut', share: rate.value, loss: true }], population: rate.denominator }
  }
  const rows = categoryRows(report, BREAKDOWN_KINDS[source])
  const total = rows.reduce((sum, row) => sum + row.value, 0)
  if (!total) return null
  // Les segments d'activité de la banque sont toujours tous visibles, dont celui qui porte le taux.
  const limit = source === 'bank' ? rows.length : MAX_ROWS
  const sorted = [...rows].sort((left, right) => right.value - left.value)
  return {
    title: source === 'bank' ? `Activité${rows[0].horizon ? ` sur ${rows[0].horizon}` : ''}` : 'Répartition par risque et valeur',
    rows: sorted.slice(0, limit).map(row => ({
      label: segmentLabel(source, row.label), share: row.value / total,
      loss: source === 'bank' && row.label === INACTIVE_SEGMENT,
    })),
    hidden: Math.max(0, sorted.length - limit), population: total,
  }
}

/** Contenu affiché pour une source : carte, titre, chiffres clés, répartition et provenance du taux. */
export function describeSource(source, report, pendingReason) {
  const words = WORDS[source]
  const rate = report ? sourceRate(source, report) : { value: null, reason: pendingReason }
  const customers = report?.customer_count
  const known = rate.value !== null
  // Le taux porte parfois sur une partie du registre (KKBox) : sa population est alors rappelée à côté.
  const partial = known && rate.denominator !== customers
  const loading = rate.reason === 'loading'
  const customersText = typeof customers === 'number' ? `${formatValue(customers)} clients` : 'Effectif non disponible'
  const missing = loading ? MISSING_REASONS.loading : RATE_MISSING
  let title = missing
  if (known) {
    title = rate.lost === null ? `${percent(rate.value)} ${words.lost}.` : `${formatValue(rate.lost)} ${words.headline[rate.lost < 2 ? 0 : 1]}`
  } else if (loading) {
    title = `Portefeuille ${CARD_STYLES[source].name}`
  }
  return {
    source, rate, partial, customers, title, missing,
    text: known ? words.text(percent(rate.value), formatValue(rate.denominator), rate.horizon) : MISSING_REASONS[rate.reason] || 'L’indicateur n’est pas disponible pour ce lot.',
    lostLabel: words.lost,
    breakdown: report?.batch_id ? breakdown(source, report, rate) : null,
    card: {
      source, title: CARD_STYLES[source].label, erosion: known ? rate.value : 0,
      line1: loading ? SOURCES[source] : customersText, line2: known ? `${percent(rate.value)} ${words.lost}${partial ? ` sur ${formatValue(rate.denominator)}` : ''}` : missing,
    },
  }
}

export function rateReference(rate) {
  const basis = { publication: 'Publication (instantané)', observation: 'Observation', model: 'Sortie de modèle' }[rate.basis]
  return [basis, formatDate(rate.reference)].filter(Boolean).join(' · ')
}
