import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { applyTheme, readTheme, saveTheme } from '../theme'
import { scopedSources } from './DataDisplay'
import Intro, { introSeen } from './Intro'

const navItems = [
  { to: '/', label: 'Dashboard', roles: ['analyst', 'manager', 'admin'] },
  { to: '/customers', label: 'Clients', roles: ['analyst', 'manager', 'admin'] },
  { to: '/proposals', label: 'Propositions', roles: ['analyst', 'manager', 'admin'] },
  { to: '/copilot', label: 'Copilot', roles: ['analyst', 'manager', 'admin'] },
  { to: '/validation', label: 'Validation', roles: ['manager'] },
  { to: '/crm', label: 'CRM', roles: ['manager'] },
  { to: '/campaigns', label: 'Campagnes', roles: ['manager'] },
  { to: '/alerts', label: 'Alertes & exports', roles: ['analyst', 'manager', 'admin'] },
  { to: '/admin', label: 'Administration', roles: ['admin'] },
]

function Account({ profile, logout }) {
  const details = useRef(null)
  const name = profile?.username || profile?.subject || ''

  useEffect(() => {
    function close(event) {
      if (event.type === 'keydown' ? event.key === 'Escape' : !details.current?.contains(event.target)) details.current?.removeAttribute('open')
    }
    document.addEventListener('pointerdown', close)
    document.addEventListener('keydown', close)
    return () => {
      document.removeEventListener('pointerdown', close)
      document.removeEventListener('keydown', close)
    }
  }, [])

  return <details className="account" ref={details}>
    <summary className="btn-glass" aria-label={`Compte ${name}`} title={name}>{name.slice(0, 2).toUpperCase() || '?'}</summary>
    <div className="panel user-box">
      <div className="user-name">{name}</div>
      <div className="user-roles">{(profile?.roles || []).join(', ') || 'aucun rôle'}</div>
      <div className="scope-pill" title="Périmètres de données">Scopes: {(profile?.scopes || []).join(', ') || 'aucun'}</div>
      <button type="button" className="btn-secondary" onClick={logout}>Se déconnecter</button>
    </div>
  </details>
}

export default function Layout() {
  const { profile, logout, hasRole } = useAuth()
  const { pathname } = useLocation()
  const [theme, setTheme] = useState(readTheme)
  const [introOpen, setIntroOpen] = useState(() => !introSeen())
  const nav = useRef(null)
  const sources = useMemo(() => scopedSources(profile), [profile])
  const closeIntro = useCallback(() => setIntroOpen(false), [])
  const dark = theme === 'dark'

  useEffect(() => { applyTheme(theme) }, [theme])

  // Menu défilant : l'entrée active reste visible.
  useEffect(() => {
    const link = nav.current?.querySelector('.active')
    if (link) nav.current.scrollLeft = link.offsetLeft - (nav.current.clientWidth - link.offsetWidth) / 2
  }, [pathname])

  useEffect(() => {
    document.body.classList.toggle('intro-open', introOpen)
    return () => document.body.classList.remove('intro-open')
  }, [introOpen])

  function toggleTheme() {
    const next = dark ? 'light' : 'dark'
    saveTheme(next)
    setTheme(next)
  }

  function replayIntro() {
    window.scrollTo(0, 0)
    setIntroOpen(true)
  }

  const themeButton = <button type="button" className="btn-glass" onClick={toggleTheme}>{dark ? 'Mode clair' : 'Mode sombre'}</button>

  return (
    <>
      <div className="halo" aria-hidden="true"><i /><i /></div>
      {introOpen && <Intro sources={sources} themeButton={themeButton} onEnter={closeIntro} />}
      <div className="app-shell" inert={introOpen ? '' : undefined}>
        <header className="topbar">
          <div className="brand brand-title">Customer Intelligence</div>
          <nav className="nav" aria-label="Navigation" ref={nav}>
            {navItems.filter((i) => hasRole(...i.roles)).map((item) => (
              <NavLink key={item.to} to={item.to} end={item.to === '/'} className={({ isActive }) => isActive ? 'nav-link active' : 'nav-link'}>
                {item.label}
              </NavLink>
            ))}
          </nav>
          <div className="topbar-actions">
            <button type="button" className="btn-glass" onClick={replayIntro}>Revoir l'intro</button>
            {themeButton}
            <Account profile={profile} logout={logout} />
          </div>
        </header>

        <main className="main content">
          <Outlet context={{ introOpen }} />
        </main>

        <footer className="footer">
          <span>PFA — socle applicatif · Plateforme de décision client</span>
          <span>Accès contrôlé par Keycloak — autorisations appliquées par l'API FastAPI.</span>
        </footer>
      </div>
    </>
  )
}
