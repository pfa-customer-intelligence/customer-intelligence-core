import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import keycloak from './keycloak'
import { fetchMe } from '../api/client'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [status, setStatus] = useState('loading') // loading | ready | error
  const [error, setError] = useState(null)
  const [profile, setProfile] = useState(null)

  useEffect(() => {
    let mounted = true

    async function boot() {
      try {
        const authenticated = await keycloak.init({
          onLoad: 'login-required',
          pkceMethod: 'S256',
          checkLoginIframe: false,
        })
        if (!mounted) return
        if (!authenticated) {
          setStatus('error')
          setError('Authentification requise.')
          return
        }
        // Load backend-validated identity (roles/scopes) from API.
        const me = await fetchMe()
        if (!mounted) return
        setProfile(me)
        setStatus('ready')

        // Keep token fresh; logout on refresh failure.
        const refresh = setInterval(async () => {
          try {
            await keycloak.updateToken(30)
          } catch {
            clearInterval(refresh)
            keycloak.logout()
          }
        }, 20000)
        return () => clearInterval(refresh)
      } catch (e) {
        if (!mounted) return
        setStatus('error')
        setError(e?.message || 'Erreur d\'initialisation de l\'authentification.')
      }
    }

    const cleanupPromise = boot()
    return () => {
      mounted = false
      Promise.resolve(cleanupPromise).then((cleanup) => cleanup && cleanup())
    }
  }, [])

  const value = useMemo(() => ({
    status,
    error,
    profile,
    token: keycloak.token,
    hasRole: (...roles) => {
      const granted = new Set(profile?.roles || [])
      return roles.some((r) => granted.has(r)) || granted.has('admin')
    },
    logout: () => keycloak.logout(),
    login: () => keycloak.login(),
  }), [status, error, profile])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}
