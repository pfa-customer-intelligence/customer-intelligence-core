import { Navigate } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'

export default function ProtectedRoute({ roles, children }) {
  const { status, hasRole } = useAuth()

  if (status === 'loading') return <div className="page-state">Chargement de la session...</div>
  if (status === 'error') return <Navigate to="/login-error" replace />
  if (roles && !hasRole(...roles)) return <Navigate to="/forbidden" replace />
  return children
}
