import { apiBase, backendDemoMode, fixtureMode, json, query, request } from './client'
import { demo } from './demo'
import type { Activity, Audit, Document, ErrorSummary, Incident, IncidentReport, Investigation, InvestigationEvidence, InvestigationSummary, Log, MetricName, MetricResult, Plan, RCA, SearchResult, Service, ServiceHealth, Session, Trace, User } from './types'

export interface Gateway {
  login(email: string, password: string, role?: User['role']): Promise<Session>
  me(): Promise<User>
  services(): Promise<Service[]>
  dependencies(serviceId: string): Promise<string[]>
  incidents(filters?: { status?: string; severity?: string; search?: string }): Promise<Incident[]>
  incident(id: string): Promise<Incident>
  dashboard(): Promise<Record<string, number>>
  history(id: string): Promise<{ kind: string; detail: Record<string, unknown>; at: string }[]>
  transition(id: string, status: string, version: number, summary?: string): Promise<Incident>
  investigations(id: string): Promise<InvestigationSummary[]>
  investigation(id: string, run: string): Promise<Investigation>
  evidence(id: string, run: string): Promise<InvestigationEvidence>
  startInvestigation(id: string): Promise<{ run_id: string; status: string }>
  cancelInvestigation(id: string, run: string): Promise<{ status: string }>
  streamingTicket(id: string): Promise<{ ticket: string; expires_in: number }>
  rca(id: string, run?: string): Promise<RCA>
  plans(id: string): Promise<Plan[]>
  propose(id: string, run: string, hypothesis: string): Promise<Plan>
  planAction(id: string, plan: Plan, action: string, reason?: string): Promise<Plan>
  audit(id: string, plan: string): Promise<Audit[]>
  report(id: string): Promise<IncidentReport>
  documents(): Promise<Document[]>
  document(id: string): Promise<Document>
  upload(input: { title: string; document_id: string; file_path: string; doc_type: string; service_names: string[]; file: File }): Promise<unknown>
  reindex(id: string): Promise<Document>
  deleteDocument(id: string): Promise<void>
  searchKnowledge(text: string): Promise<SearchResult>
  logs(service: string, range: number): Promise<Log[]>
  metric(service: string, name: MetricName, range: number): Promise<MetricResult>
  errors(service: string, range: number): Promise<ErrorSummary>
  health(service: string): Promise<ServiceHealth>
  trace(service: string, traceId: string, range: number): Promise<Trace>
  stream(id: string, run: string, onEvent: (event: Activity) => void, signal: AbortSignal): Promise<void>
}

const incidentPath = (id: string) => `/incidents/${encodeURIComponent(id)}`
const planPath = (id: string, plan: string) => `${incidentPath(id)}/remediation/plans/${encodeURIComponent(plan)}`
const telemetryPath = (service: string) => `/telemetry/services/${encodeURIComponent(service)}`
const windowParams = (minutes: number) => query({ start: new Date(Date.now() - minutes * 60_000).toISOString(), end: new Date().toISOString() })

export const api: Gateway = fixtureMode ? demo : {
  login: (email, password, role) => request('/auth/login', json('POST', backendDemoMode ? { email, password, role } : { email, password })),
  me: () => request('/auth/me'),
  services: () => request('/services'),
  dependencies: id => request(`/services/${id}/dependencies`),
  incidents: filters => request(`/incidents${query(filters || {})}`),
  incident: id => request(incidentPath(id)),
  dashboard: () => request('/incidents/dashboard'),
  history: id => request(`${incidentPath(id)}/history`),
  transition: (id, status, version, summary) => request(`${incidentPath(id)}/transitions`, json('POST', { status, version, summary })),
  investigations: id => request(`${incidentPath(id)}/investigations`),
  investigation: (id, run) => request(`${incidentPath(id)}/investigations/${run}`),
  evidence: (id, run) => request(`${incidentPath(id)}/investigations/${run}/evidence`),
  startInvestigation: id => request(`${incidentPath(id)}/investigations`, json('POST')),
  cancelInvestigation: (id, run) => request(`${incidentPath(id)}/investigations/${run}/cancel`, json('POST')),
  streamingTicket: id => request('/auth/streaming-ticket', json('POST', { incident_id: id })),
  rca: (id, run) => request(`${incidentPath(id)}/rca${query({ investigation_id: run })}`),
  plans: id => request(`${incidentPath(id)}/remediation/plans`),
  propose: (id, run, hypothesis) => request(`${incidentPath(id)}/remediation/plans`, json('POST', { investigation_id: run, hypothesis_id: hypothesis, idempotency_key: crypto.randomUUID() })),
  planAction: (id, plan, action, reason) => {
    const body = action === 'reject' ? { reason } : action.includes('rollback') && action !== 'request-rollback' ? { rollback_hash: plan.rollback_hash } : ['approve', 'execute'].includes(action) ? { plan_hash: plan.plan_hash } : undefined
    return request(`${planPath(id, plan.id)}/${action}`, json('POST', body))
  },
  audit: (id, plan) => request(`${planPath(id, plan)}/history`),
  report: id => request(`${incidentPath(id)}/report`),
  documents: () => request('/knowledge-base/documents'),
  document: id => request(`/knowledge-base/documents/${encodeURIComponent(id)}`),
  upload: input => request(`/knowledge-base/documents/upload${query({ document_id: input.document_id, filename: input.file_path, title: input.title, doc_type: input.doc_type })}&${input.service_names.map(name => `service_name=${encodeURIComponent(name)}`).join('&')}`, { method: 'POST', body: input.file }),
  reindex: id => request(`/knowledge-base/documents/${encodeURIComponent(id)}/reindex`, json('POST')),
  deleteDocument: id => request(`/knowledge-base/documents/${encodeURIComponent(id)}`, json('DELETE')),
  searchKnowledge: text => request('/knowledge-base/search', json('POST', { query: text, limit: 8, rerank: true })),
  logs: (service, range) => request(`${telemetryPath(service)}/logs${windowParams(range)}`),
  metric: (service, name, range) => request(`${telemetryPath(service)}/metrics${windowParams(range)}&metric=${name}`),
  errors: (service, range) => request(`${telemetryPath(service)}/errors${windowParams(range)}`),
  health: service => request(`${telemetryPath(service)}/health`),
  trace: (service, traceId, range) => request(`${telemetryPath(service)}/traces/${encodeURIComponent(traceId)}${windowParams(range)}`),
  stream: async (id, run, onEvent, signal) => {
    const { ticket } = await api.streamingTicket(id)
    const response = await fetch(`${apiBase}${incidentPath(id)}/investigations/${run}/stream?ticket=${encodeURIComponent(ticket)}`, { signal, cache: 'no-store' })
    if (!response.ok || !response.body) throw new Error('Investigation stream unavailable.')
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (!signal.aborted) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const events = buffer.split('\n\n')
      buffer = events.pop() || ''
      events.forEach(item => {
        const data = item.split('\n').find(line => line.startsWith('data: '))
        if (data) { try { onEvent(JSON.parse(data.slice(6)) as Activity) } catch { /* Ignore malformed stream frame. */ } }
      })
    }
  },
}

export type DemoScenario = { key: string; title: string; service: string; severity: string; cause: string }
export async function demoScenarios(): Promise<DemoScenario[]> {
  if (!backendDemoMode) throw new Error('Backend demo mode is not enabled.')
  return request('/demo/scenarios')
}
export async function injectDemoScenario(key: string, idempotencyKey: string): Promise<{ incident_id: string; correlation_id: string }> {
  if (!backendDemoMode) throw new Error('Backend demo mode is not enabled.')
  return request(`/demo/scenarios/${encodeURIComponent(key)}/inject`, json('POST', { idempotency_key: idempotencyKey }))
}
