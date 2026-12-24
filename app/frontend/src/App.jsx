import { Navigate, Route, Routes } from 'react-router-dom'
import { useAuth } from './auth/AuthContext'
import Layout from './components/Layout'
import ProtectedRoute from './components/ProtectedRoute'
import Dashboard from './pages/Dashboard'
import Customers from './pages/Customers'
import CustomerDetail from './pages/CustomerDetail'
import Proposals from './pages/Proposals'
import ProposalDetail from './pages/ProposalDetail'
import Copilot from './pages/Copilot'
import Validation from './pages/Validation'
import Crm from './pages/Crm'
import TicketDetail from './pages/TicketDetail'
import Campaigns from './pages/Campaigns'
import CampaignDetail from './pages/CampaignDetail'
import AlertsExports from './pages/AlertsExports'
import Admin from './pages/Admin'
import AccessDenied from './pages/AccessDenied'
import LoginError from './pages/LoginError'

export default function App() {
  const { status } = useAuth()

  if (status === 'loading') {
    return <div className="page-state">Chargement de la session Keycloak...</div>
  }

  return (
    <Routes>
      <Route path="/login-error" element={<LoginError />} />
      <Route path="/forbidden" element={<AccessDenied />} />
      <Route element={<ProtectedRoute><Layout /></ProtectedRoute>}>
        <Route index element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><Dashboard /></ProtectedRoute>} />
        <Route path="customers" element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><Customers /></ProtectedRoute>} />
        <Route path="customers/*" element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><CustomerDetail /></ProtectedRoute>} />
        <Route path="proposals" element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><Proposals /></ProtectedRoute>} />
        <Route path="proposals/:proposalId" element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><ProposalDetail /></ProtectedRoute>} />
        <Route path="copilot" element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><Copilot /></ProtectedRoute>} />
        <Route path="validation" element={<ProtectedRoute roles={['manager']}><Validation /></ProtectedRoute>} />
        <Route path="crm" element={<ProtectedRoute roles={['manager']}><Crm /></ProtectedRoute>} />
        <Route path="crm/tickets/:ticketId" element={<ProtectedRoute roles={['manager']}><TicketDetail /></ProtectedRoute>} />
        <Route path="campaigns" element={<ProtectedRoute roles={['manager']}><Campaigns /></ProtectedRoute>} />
        <Route path="campaigns/:campaignId" element={<ProtectedRoute roles={['manager']}><CampaignDetail /></ProtectedRoute>} />
        <Route path="alerts" element={<ProtectedRoute roles={['analyst', 'manager', 'admin']}><AlertsExports /></ProtectedRoute>} />
        <Route path="admin" element={<ProtectedRoute roles={['admin']}><Admin /></ProtectedRoute>} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
