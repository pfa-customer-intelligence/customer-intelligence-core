import { useState } from 'react'
import { fetchCustomers } from '../api/client'

export default function Customers() {
  const [source, setSource] = useState('')
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(false)

  async function load(e) {
    e.preventDefault()
    setLoading(true)
    setError(null)
    try {
      const data = await fetchCustomers({ source: source || undefined, page: 1, page_size: 25 })
      setResult(data)
    } catch (err) {
      setResult(null)
      setError(err.code === 'forbidden_scope'
        ? "Accès refusé : ce périmètre de données n'est pas accordé à votre compte."
        : (err.message || 'Erreur lors du chargement.'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="page">
      <h1>Clients</h1>
      <p className="muted">Point d'entrée T18. L'appel passe par l'API FastAPI, qui vérifie le rôle et le périmètre source côté serveur.</p>

      <form className="filters" onSubmit={load}>
        <label>
          Source
          <select value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">Toutes (selon scopes)</option>
            <option value="telco">Telco</option>
            <option value="kkbox">KKBox</option>
            <option value="amex">AmEx</option>
            <option value="bank">Bank</option>
          </select>
        </label>
        <button className="btn-primary" type="submit" disabled={loading}>{loading ? 'Chargement...' : 'Interroger l\'API'}</button>
      </form>

      {error && <div className="alert error">{error}</div>}
      {result && (
        <div className="panel">
          <h2>Réponse API</h2>
          <p>{result.message}</p>
          <pre className="code">{JSON.stringify(result.context, null, 2)}</pre>
        </div>
      )}
    </div>
  )
}
