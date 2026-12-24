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

function query(params) {
  const search = new URLSearchParams(Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''))
  return search.size ? `?${search}` : ''
}

export function fetchMe() {
  return request('/auth/me')
}

export function fetchHealth() {
  return request('/health')
}

export function fetchCustomers(params = {}, signal) {
  return request(`/customers${query(params)}`, { signal })
}

export function fetchCustomer(customerId, signal) {
  return request(`/customers/${encodeURIComponent(customerId)}`, { signal })
}

export function fetchDashboard(params = {}, signal) {
  return request(`/dashboard${query(params)}`, { signal })
}

export function fetchAdminConfig() {
  return request('/admin/config')
}

export function fetchProposals(params = {}, signal) {
  return request(`/retention/proposals${query(params)}`, { signal })
}

export function fetchProposal(proposalId, signal) {
  return request(`/retention/proposals/${encodeURIComponent(proposalId)}`, { signal })
}

export function decideProposal(proposalId, body) {
  return request(`/retention/proposals/${encodeURIComponent(proposalId)}/decision`, {
    method: 'POST', body: JSON.stringify(body),
  })
}

export function fetchDecision(proposalId, signal) {
  return request(`/retention/proposals/${encodeURIComponent(proposalId)}/decision`, { signal })
}

export function reviseProposal(proposalId, body) {
  return request(`/retention/proposals/${encodeURIComponent(proposalId)}/revisions`, {
    method: 'POST', body: JSON.stringify(body),
  })
}

export function recoverTicket(proposalId, body) {
  return request(`/retention/proposals/${encodeURIComponent(proposalId)}/ticket/recover`, {
    method: 'POST', body: JSON.stringify(body),
  })
}

export function fetchBudget(source, signal) {
  return request(`/retention/budget${query({ source })}`, { signal })
}

export function setBudget(source, capAmount) {
  return request(`/retention/budget/${encodeURIComponent(source)}`, {
    method: 'PUT', body: JSON.stringify({ cap_amount: capAmount }),
  })
}

export function fetchTickets(params = {}, signal) {
  return request(`/crm/tickets${query(params)}`, { signal })
}

export function fetchTicket(ticketId, signal) {
  return request(`/crm/tickets/${encodeURIComponent(ticketId)}`, { signal })
}

export function updateTicket(ticketId, body) {
  return request(`/crm/tickets/${encodeURIComponent(ticketId)}`, {
    method: 'PATCH', body: JSON.stringify(body),
  })
}

export function addContactResult(ticketId, body) {
  return request(`/crm/tickets/${encodeURIComponent(ticketId)}/results`, {
    method: 'POST', body: JSON.stringify(body),
  })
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

export function fetchCampaigns(params = {}, signal) {
  return request(`/campaigns${query(params)}`, { signal })
}

export function fetchCampaignOffers(source, signal) {
  return request(`/campaigns/offers${query({ source })}`, { signal })
}

export function fetchCampaign(campaignId, signal) {
  return request(`/campaigns/${encodeURIComponent(campaignId)}`, { signal })
}

export function createCampaign(body) {
  return request('/campaigns', { method: 'POST', body: JSON.stringify(body) })
}

export function updateCampaign(campaignId, body) {
  return request(`/campaigns/${encodeURIComponent(campaignId)}`, {
    method: 'PATCH', body: JSON.stringify(body),
  })
}

export function fetchCampaignTargeting(campaignId, signal) {
  return request(`/campaigns/${encodeURIComponent(campaignId)}/targeting`, { signal })
}

export function simulateCampaign(campaignId) {
  return request(`/campaigns/${encodeURIComponent(campaignId)}/simulate`, { method: 'POST' })
}

export function fetchCampaignProposals(campaignId, params = {}, signal) {
  return request(`/campaigns/${encodeURIComponent(campaignId)}/proposals${query(params)}`, { signal })
}

export function attachProposalToCampaign(campaignId, proposalId) {
  return request(`/campaigns/${encodeURIComponent(campaignId)}/proposals/${encodeURIComponent(proposalId)}`, {
    method: 'POST',
  })
}

export function fetchAlerts(params = {}, signal) {
  return request(`/alerts${query(params)}`, { signal })
}

export function fetchAlertRules(signal) {
  return request('/alerts/rules', { signal })
}

export function fetchExports(params = {}, signal) {
  return request(`/exports${query(params)}`, { signal })
}

export function createExport(payload, idempotencyKey) {
  return request('/exports', {
    method: 'POST',
    body: JSON.stringify(payload),
    headers: { 'Idempotency-Key': idempotencyKey },
  })
}

export function fetchExportAudit(params = {}, signal) {
  return request(`/exports/audit${query(params)}`, { signal })
}

export async function downloadExport(exportId) {
  const headers = new Headers()
  if (keycloak.token) headers.set('Authorization', `Bearer ${keycloak.token}`)
  const res = await fetch(`${BASE}/exports/${encodeURIComponent(exportId)}/download`, { headers })
  if (!res.ok) {
    let body = null
    try { body = await res.json() } catch { body = null }
    const err = (body && body.error) || { code: 'http_error', message: `HTTP ${res.status}` }
    const e = new Error(err.message || 'Téléchargement impossible')
    e.code = err.code
    e.status = res.status
    e.payload = body
    throw e
  }
  const disposition = res.headers.get('content-disposition') || ''
  const match = /filename="([^"]+)"/.exec(disposition)
  return { blob: await res.blob(), filename: match ? match[1] : `export-${exportId.slice(0, 8)}` }
}
