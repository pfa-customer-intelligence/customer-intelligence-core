import { useAuth } from '../auth/AuthContext'

export default function LoginError() {
  const { error, login } = useAuth()
  return (
    <div className="page-state">
      <h1>Connexion impossible</h1>
      <p>{error || "La session Keycloak n'a pas pu être initialisée."}</p>
      <button className="btn-primary" onClick={login}>Réessayer</button>
    </div>
  )
}
