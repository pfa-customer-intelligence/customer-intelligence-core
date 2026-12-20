import keycloak from '../auth/keycloak'

const BASE = import.meta.env.VITE_API_BASE_URL || '/api/v1'

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {})
  if (keycloak.token) headers.set('Authorization', `Bearer ${keycloak.token}`)
  if (!headers.has('Content-Type') && options.body) headers.set('Content-Type', 'application/json')

  const res = await fetch(`${BASE}${path}`, { ...options, headers })
  const contentType = res.headers.get('content-type') || ''
  const body = contentType.includes('application/json') ? await res.json() : await res.text()

  if (!res.ok) {
    const err = (body && body.error) || { code: 'http_error', message: `HTTP ${res.status}` }
    const e = new Error(err.message || 'Request failed')
    e.code = err.code
    e.status = res.status
    e.payload = body
    throw e
  }
  return body
}

export function fetchMe() {
  return request('/auth/me')
}

export function fetchHealth() {
  return request('/health')
}

export function fetchCustomers(params = {}, signal) {
  const q = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') q.set(k, v)
  })
  const suffix = q.toString() ? `?${q.toString()}` : ''
  return request(`/customers${suffix}`, { signal })
}

export function fetchCustomer(customerId, signal) {
  return request(`/customers/${encodeURIComponent(customerId)}`, { signal })
}

export function fetchDashboard(params = {}, signal) {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value))
  return request(`/dashboard${query.size ? `?${query}` : ''}`, { signal })
}

export function fetchAdminConfig() {
  return request('/admin/config')
}

export function fetchProposals(params = {}, signal) {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''))
  return request(`/retention/proposals${query.size ? `?${query}` : ''}`, { signal })
}

export function fetchProposal(proposalId, signal) {
  return request(`/retention/proposals/${encodeURIComponent(proposalId)}`, { signal })
}

export function startCopilotRun(question, previousRunId) {
  return request('/copilot/runs', {
    method: 'POST',
    body: JSON.stringify(previousRunId ? { question, previous_run_id: previousRunId } : { question }),
  })
}

export function fetchRun(runId, signal) {
  return request(`/runs/${encodeURIComponent(runId)}`, { signal })
}
