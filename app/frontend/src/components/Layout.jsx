import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'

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

export default function Layout() {
  const { profile, logout, hasRole } = useAuth()

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">CI</div>
          <div>
            <div className="brand-title">Customer Intelligence</div>
            <div className="brand-sub">PFA — socle applicatif</div>
          </div>
        </div>

        <nav className="nav">
          {navItems.filter((i) => hasRole(...i.roles)).map((item) => (
            <NavLink key={item.to} to={item.to} end={item.to === '/'} className={({ isActive }) => isActive ? 'nav-link active' : 'nav-link'}>
              {item.label}
            </NavLink>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="user-box">
            <div className="user-name">{profile?.username || profile?.subject}</div>
            <div className="user-roles">{(profile?.roles || []).join(', ') || 'aucun rôle'}</div>
          </div>
          <button className="btn-secondary" onClick={logout}>Se déconnecter</button>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div>
            <div className="topbar-title">Plateforme de décision client</div>
            <div className="topbar-sub">Accès contrôlé par Keycloak — autorisations appliquées par l'API FastAPI.</div>
          </div>
          <div className="scope-pill" title="Périmètres de données">
            Scopes: {(profile?.scopes || []).join(', ') || 'aucun'}
          </div>
        </header>
        <div className="content">
          <Outlet />
        </div>
      </main>
    </div>
  )
}
