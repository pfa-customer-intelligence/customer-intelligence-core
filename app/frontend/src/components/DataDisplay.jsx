export const SOURCES = { telco: 'Telco', kkbox: 'KKBox', amex: 'AmEx', bank: 'Bank (TTRS)' }

export function scopedSources(profile) {
  const scopes = profile?.scopes || []
  return Object.keys(SOURCES).filter(source => scopes.includes('*') || scopes.includes(`source:${source}`))
}

export function labelOrigin(origin) {
  return { observed: 'Observée', synthetic: 'Synthétique', replayed: 'Rejouée' }[origin] || 'Non renseignée'
}

export function formatValue(value, unit) {
  if (value === null || value === undefined || value === '') return 'Non disponible'
  if (typeof value !== 'number') return String(value)
  if (unit === 'ratio') return new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 2 }).format(value)
  const formatted = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(value)
  return unit ? `${formatted} ${unit}` : formatted
}

export function formatDate(value) {
  if (!value) return 'Non disponible'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('fr-FR', { timeZone: 'UTC', dateStyle: 'medium' }).format(date)
}

export function Status({ status }) {
  return <span className={`data-status ${status}`}>{({ available: 'Disponible', stale: 'Périmée / historique', unavailable: 'Indisponible', undated_snapshot: 'Sans historique daté' })[status] || status}</span>
}
