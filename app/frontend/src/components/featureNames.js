// Noms affichés des variables des modèles ; une variable inconnue garde son nom technique.
const FEATURE_NAMES = {
  transaction_count_30d: 'Transactions sur 30 jours',
  paid_amount_30d: 'Montant payé sur 30 jours',
  listening_days_30d: 'Jours d’écoute sur 30 jours',
  listening_seconds_30d: 'Temps d’écoute sur 30 jours',
  plan_days: 'Durée de la formule',
  plan_list_price: 'Prix affiché de la formule',
  plan_paid_amount: 'Montant payé pour l’abonnement en cours',
  plan_discount: 'Remise sur l’abonnement en cours',
  plan_price_per_day: 'Prix payé par jour',
  plan_auto_renew: 'Renouvellement automatique',
  payment_method_id: 'Moyen de paiement',
  transaction_count_total: 'Transactions depuis 2015',
  cancel_count_total: 'Annulations passées',
  churn_count_total: 'Départs passés',
  days_since_last_transaction: 'Jours depuis la dernière transaction',
  days_since_last_cancel: 'Jours depuis la dernière annulation',
  cancelled_after_last_payment: 'Annulation après le dernier paiement',
  auto_renew_share: 'Part des paiements automatiques',
  plan_change_count: 'Changements de formule',
  price_change_count: 'Changements de prix',
  days_since_registration: 'Ancienneté depuis l’inscription',
  days_since_first_transaction: 'Ancienneté depuis la première transaction',
  listening_days_7d: 'Jours d’écoute sur 7 jours',
  listening_days_90d: 'Jours d’écoute sur 90 jours',
  listening_seconds_7d: 'Temps d’écoute sur 7 jours',
  listening_seconds_90d: 'Temps d’écoute sur 90 jours',
  unique_tracks_7d: 'Titres différents sur 7 jours',
  unique_tracks_30d: 'Titres différents sur 30 jours',
  unique_tracks_90d: 'Titres différents sur 90 jours',
  completed_share_7d: 'Titres écoutés en entier sur 7 jours',
  completed_share_30d: 'Titres écoutés en entier sur 30 jours',
  completed_share_90d: 'Titres écoutés en entier sur 90 jours',
  days_since_last_listening: 'Jours depuis la dernière écoute',
  listening_days_change: 'Évolution des jours d’écoute sur un mois',
  listening_seconds_change: 'Évolution du temps d’écoute sur un mois',
  registered_via: 'Canal d’inscription',
  n_statements: 'Nombre de relevés',
  days_covered: 'Jours entre le premier et le dernier relevé',
  mean_days_between: 'Écart moyen entre deux relevés (jours)',
  last_days_between: 'Jours entre les deux derniers relevés',
}

// AmEx : les noms d'origine (P_2, D_39…) sont anonymes, seule la mesure calculée sur les relevés est traduite.
const AMEX_MEASURES = {
  last: 'dernier relevé',
  first: 'premier relevé',
  mean: 'moyenne des relevés',
  std: 'écart type des relevés',
  min: 'minimum des relevés',
  max: 'maximum des relevés',
  last_minus_mean: 'dernier relevé moins moyenne',
  last_minus_first: 'dernier relevé moins premier',
  distinct: 'nombre de valeurs différentes',
}
const AMEX_FEATURE = new RegExp(`^([BDPRS]_\\d+)_(${Object.keys(AMEX_MEASURES).join('|')})$`)

export function featureName(name) {
  const amex = AMEX_FEATURE.exec(name)
  return amex ? `${amex[1]}, ${AMEX_MEASURES[amex[2]]}` : FEATURE_NAMES[name] || name
}

// Variables les plus importantes d'abord, quel que soit leur signe.
export const byImportance = values => Object.entries(values).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
