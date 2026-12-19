import { useEffect, useState } from 'react'
import { fetchAdminConfig } from '../api/client'

export default function Admin() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    fetchAdminConfig()
      .then(setData)
      .catch((e) => setError(e.code === 'forbidden_role' ? "Accès refusé : rôle administrateur requis." : e.message))
  }, [])

  return (
    <div className="page">
      <h1>Administration</h1>
      <p className="muted">Zone réservée au rôle <code>admin</code>. Le contrôle est appliqué par le backend (pas seulement par la navigation).</p>
      {error && <div className="alert error">{error}</div>}
      {data && (
        <div className="panel">
          <h2>Configuration</h2>
          <p>{data.message}</p>
          <pre className="code">{JSON.stringify(data.context, null, 2)}</pre>
        </div>
      )}
    </div>
  )
}
