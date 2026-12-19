import { useEffect, useState } from 'react'
import { fetchHealth } from '../api/client'
import { useAuth } from '../auth/AuthContext'

export default function Dashboard() {
  const { profile } = useAuth()
  const [health, setHealth] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    fetchHealth().then(setHealth).catch((e) => setError(e.message))
  }, [])

  return (
    <div className="page">
      <h1>Dashboard</h1>
      <p className="muted">Socle T17 : authentification, rôles et conventions d'API. Les indicateurs métier seront branchés sur les tables Gold (T19).</p>

      <div className="cards">
        <div className="card">
          <div className="card-label">Utilisateur</div>
          <div className="card-value">{profile?.username || profile?.subject}</div>
          <div className="card-meta">Rôles: {(profile?.roles || []).join(', ') || '—'}</div>
        </div>
        <div className="card">
          <div className="card-label">Périmètre</div>
          <div className="card-value">{(profile?.scopes || []).length || 0} scope(s)</div>
          <div className="card-meta">{(profile?.scopes || []).join(', ') || 'Aucun périmètre accordé'}</div>
        </div>
        <div className="card">
          <div className="card-label">API</div>
          <div className="card-value">{health ? health.status : '...'}</div>
          <div className="card-meta">{error ? `Erreur: ${error}` : (health ? `${health.service} v${health.version}` : 'Vérification...')}</div>
        </div>
      </div>

      <div className="panel">
        <h2>Modules à raccorder</h2>
        <ul className="list">
          <li><strong>T18</strong> — Exploration et fiche client (recherche, filtres, historique, scores).</li>
          <li><strong>T19</strong> — Dashboard décisionnel (indicateurs Gold, comparaisons temporelles).</li>
          <li><strong>T20/T21</strong> — Copilot et Retention Agent (actions bornées, validation humaine).</li>
          <li><strong>T22/T23/T24</strong> — CRM, campagnes, alertes et exports.</li>
        </ul>
      </div>
    </div>
  )
}
