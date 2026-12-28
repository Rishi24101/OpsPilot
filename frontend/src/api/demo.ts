import type { Gateway } from './data'
import type { Activity, Audit, Document, Evidence, Incident, IncidentReport, Investigation, InvestigationEvidence, Log, MetricName, MetricResult, Plan, RCA, Service, Trace, User } from './types'

const uid = (n: number) => `11111111-1111-4111-8111-${String(n).padStart(12, '0')}`
const ago = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString()
const org = uid(100)
const names = ['user', 'product', 'order', 'payment']
const services: Service[] = names.map((name, index) => ({
  id: uid(index + 1), name, environment: 'development',
  description: ['Identity and session management', 'Catalog and stock availability', 'Checkout and order orchestration', 'Payment authorization and settlement'][index],
  criticality: index > 1 ? 'critical' : 'high', owner: ['Identity Platform', 'Commerce Core', 'Commerce Core', 'Payments'][index],
  health: index === 2 ? 'degraded' : index === 3 ? 'unhealthy' : 'healthy', deployment_version: ['1.9.2', '2.4.0', '3.1.7', '2.8.4'][index], active: true,
}))
const dependencyMap: Record<string, string[]> = { [uid(3)]: [uid(1), uid(2), uid(4)], [uid(4)]: [uid(1)] }
let incidents: Incident[] = [
  { id: uid(201), service_id: uid(4), title: 'Payment authorization failures across checkout', description: 'Authorization errors rose after a payment gateway timeout. Affected checkout requests are retried, but some remain unsuccessful.', severity: 'P1', status: 'INVESTIGATING', assigned_user_id: uid(301), first_observed_at: ago(47), last_observed_at: ago(3), resolved_at: null, resolution_summary: null, version: 3 },
  { id: uid(202), service_id: uid(3), title: 'Order API P95 latency above SLO', description: 'Order creation is slow when waiting for downstream payment responses.', severity: 'P2', status: 'INVESTIGATING', assigned_user_id: uid(302), first_observed_at: ago(82), last_observed_at: ago(5), resolved_at: null, resolution_summary: null, version: 2 },
  { id: uid(203), service_id: uid(2), title: 'Inventory reservation mismatch', description: 'Stock reservations occasionally disagree with catalog availability.', severity: 'P2', status: 'DETECTED', assigned_user_id: null, first_observed_at: ago(146), last_observed_at: ago(42), resolved_at: null, resolution_summary: null, version: 1 },
  { id: uid(204), service_id: uid(1), title: 'Elevated login error rate', description: 'Transient identity database connection exhaustion caused failed logins.', severity: 'P3', status: 'RESOLVED', assigned_user_id: uid(301), first_observed_at: ago(1380), last_observed_at: ago(1200), resolved_at: ago(1200), resolution_summary: 'Connection limits adjusted and login flow recovered.', version: 6 },
  { id: uid(205), service_id: uid(2), title: 'Catalog cache dependency timeout', description: 'The catalog cache timed out during peak traffic.', severity: 'P3', status: 'RESOLVED', assigned_user_id: uid(302), first_observed_at: ago(4380), last_observed_at: ago(4140), resolved_at: ago(4140), resolution_summary: 'Cache endpoint recovered after dependency reset.', version: 5 },
  { id: uid(206), service_id: uid(4), title: 'Gateway response intermittently delayed', description: 'A remote gateway showed intermittent delays.', severity: 'P4', status: 'CLOSED', assigned_user_id: uid(301), first_observed_at: ago(10260), last_observed_at: ago(10020), resolved_at: ago(10020), resolution_summary: 'Upstream provider restored normal response times.', version: 7 },
]
const ev: Evidence[] = [
  { evidence_id: 'LOG-482', source: 'LOKI', summary: 'Payment authorization timeout repeated 74 times in 10 minutes', observed_at: ago(43), confidence: 0.92 },
  { evidence_id: 'MET-108', source: 'PROMETHEUS', summary: 'Payment error rate climbed to 18.4% after gateway latency spiked', observed_at: ago(42), confidence: 0.96 },
  { evidence_id: 'TRC-039', source: 'TEMPO', summary: 'Failed payment spans spent 910 ms waiting on gateway', observed_at: ago(40), confidence: 0.88 },
  { evidence_id: 'DEP-017', source: 'DEPLOYMENT', summary: 'No payment deployment in the incident window', observed_at: ago(49), confidence: 0.83 },
]
const activity: Activity[] = [
  { timestamp: ago(46), agent: 'supervisor', action: 'PLAN', summary: 'Scoped payment and order services for investigation.' },
  { timestamp: ago(44), agent: 'log_agent', action: 'EVIDENCE', evidence_id: 'LOG-482', summary: ev[0].summary },
  { timestamp: ago(42), agent: 'metrics_agent', action: 'EVIDENCE', evidence_id: 'MET-108', summary: ev[1].summary },
  { timestamp: ago(40), agent: 'trace_agent', action: 'EVIDENCE', evidence_id: 'TRC-039', summary: ev[2].summary },
  { timestamp: ago(37), agent: 'verification', action: 'COMPLETE', summary: 'Cross-checked citations and produced a provisional summary.' },
]
const runId = uid(401)
const findings = [
  { agent: 'log_agent', summary: 'Timeouts cluster around payment authorization requests.', evidence_ids: ['LOG-482'] },
  { agent: 'metrics_agent', summary: 'Error rate and gateway latency rose together.', evidence_ids: ['MET-108'] },
  { agent: 'trace_agent', summary: 'Slow gateway span precedes order response delays.', evidence_ids: ['TRC-039'] },
]
const rca: RCA = {
  incident_id: uid(201), investigation_id: runId, epistemic_status: 'PROVISIONAL',
  timeline: ev.map(item => ({ at: item.observed_at, event: item.summary, source_id: item.evidence_id })),
  dependencies: { primary_service: 'payment', upstream: ['user'], downstream: ['order'], potential_blast_radius: ['order'], observed_secondary_services: ['order'], cascade_paths: [['payment', 'order']] },
  symptoms: ['Payment error rate elevated', 'Checkout requests delayed'], findings,
  hypotheses: [
    { hypothesis_id: 'reported-1', description: 'Gateway dependency timeout is driving payment authorization failures', status: 'PROVISIONAL', supporting_evidence_ids: ['LOG-482', 'MET-108', 'TRC-039'], contradictory_evidence_ids: [], missing_evidence: ['Gateway provider status confirmation'], confidence_score: 0.84, factors: { evidence_strength: 0.92, independent_source_agreement: 1, temporal_fit: 0.95, historical_similarity: 0.25, contradiction_penalty: 0 } },
    { hypothesis_id: 'dependency', description: 'Shared identity dependency is increasing checkout latency', status: 'PROVISIONAL', supporting_evidence_ids: ['TRC-039'], contradictory_evidence_ids: ['DEP-017'], missing_evidence: ['A second independent telemetry source'], confidence_score: 0.38, factors: { evidence_strength: 0.88, independent_source_agreement: 0.5, temporal_fit: 0.8, historical_similarity: 0, contradiction_penalty: 0.2 } },
  ], confirmed_root_cause_id: null, scoring_note: 'Scores rank evidence; they are not calibrated probabilities.',
}
const now = () => new Date().toISOString()
const run: Investigation = { run_id: runId, incident_id: uid(201), status: 'complete', report: { status: 'PROVISIONAL', root_cause: null, reason: 'Gateway provider confirmation is unavailable.' }, evidence_count: ev.length, finding_count: findings.length, knowledge_count: 2, audit_timeline: activity, error_summary: null, created_at: ago(46), completed_at: ago(37) }
const demoRuns = new Map<string, Investigation>([[uid(201), run]])
const genericEvidence = (id: string): Evidence[] => {
  const title = findIncident(id).title
  return [
    { evidence_id: `LOG-${id.slice(-4)}`, source: 'LOKI', summary: `Repeated errors observed for ${title.toLowerCase()}`, observed_at: ago(5), confidence: 0.8 },
    { evidence_id: `MET-${id.slice(-4)}`, source: 'PROMETHEUS', summary: `Elevated error rate observed for ${title.toLowerCase()}`, observed_at: ago(4), confidence: 0.84 },
  ]
}
const genericRCA = (id: string): RCA => {
  const item = findIncident(id), evidence = genericEvidence(id)
  return { incident_id: id, investigation_id: demoRuns.get(id)!.run_id, epistemic_status: 'PROVISIONAL', timeline: evidence.map(row => ({ at: row.observed_at, event: row.summary, source_id: row.evidence_id })), dependencies: { primary_service: services.find(row => row.id === item.service_id)?.name || 'unknown', upstream: [], downstream: [], potential_blast_radius: [], observed_secondary_services: [], cascade_paths: [] }, symptoms: [item.description], findings: [{ agent: 'log_agent', summary: evidence[0].summary, evidence_ids: [evidence[0].evidence_id] }], hypotheses: [{ hypothesis_id: 'reported-1', description: `Possible dependency or capacity issue affecting ${item.title.toLowerCase()}`, status: 'PROVISIONAL', supporting_evidence_ids: evidence.map(row => row.evidence_id), contradictory_evidence_ids: [], missing_evidence: ['Trace and deployment corroboration'], confidence_score: 0.58, factors: { evidence_strength: 0.82, independent_source_agreement: 1, temporal_fit: 0.8, historical_similarity: 0, contradiction_penalty: 0 } }], confirmed_root_cause_id: null, scoring_note: 'Scores rank evidence; they are not calibrated probabilities.' }
}
let plans: Plan[] = [{
  id: uid(501), organization_id: org, incident_id: uid(201), investigation_id: runId, idempotency_key: 'demo-plan-1', status: 'pending_approval',
  spec: { action_type: 'reset_injected_failure', target_service_id: uid(4), target_service_name: 'payment', parameters: {}, root_cause_reference: 'reported-1', runbook_chunk_id: 'pay-07', runbook_source_reference: 'docs/knowledge/payment-gateway.md#recovery', expected_outcome: 'Clear the simulated payment gateway fault', required_permissions: ['remediation:approve', 'remediation:execute'], risk_level: 'high', prerequisites: ['Review cited evidence and runbook', 'Confirm rollback path'], verification_steps: ['Compare error rate and latency', 'Confirm service health'], rollback_plan: 'Restore the previous simulated failure state' },
  plan_hash: '8c3e89b7188e30a18142b6d5e4dc17f9c11fddc47221b9c4bea75abcc9e3a25d', proposed_by: uid(302), approved_by: null, rollback_requested_at: null, rollback_requested_by: null, rollback_approved_by: null, rollback_hash: null, execution_result: null, verification: null, created_at: ago(28),
}]
const audits: Record<string, Audit[]> = { [uid(501)]: [
  { plan_id: uid(501), actor_id: uid(302), kind: 'proposed', status: 'proposed', detail: {}, at: ago(28) },
  { plan_id: uid(501), actor_id: uid(302), kind: 'approval_requested', status: 'pending_approval', detail: {}, at: ago(25) },
] }
let documents: Document[] = [
  { document_id: 'payment-gateway', version: 'v3', title: 'Payment gateway recovery', file_path: 'docs/knowledge/payment-gateway.md', doc_type: 'runbook', service_names: ['payment'], environment: 'all', incident_category: 'dependency', content_hash: 'a62d5cb8', status: 'indexed', chunk_count: 7, created_at: ago(12000), indexed_at: ago(240), error: null },
  { document_id: 'order-latency', version: 'v2', title: 'Order latency troubleshooting', file_path: 'docs/knowledge/order-latency.md', doc_type: 'troubleshooting', service_names: ['order'], environment: 'all', incident_category: 'latency', content_hash: 'b94117b5', status: 'indexed', chunk_count: 5, created_at: ago(9000), indexed_at: ago(180), error: null },
  { document_id: 'checkout-topology', version: 'v1', title: 'Checkout service topology', file_path: 'docs/knowledge/checkout-architecture.md', doc_type: 'architecture', service_names: ['order', 'payment', 'product'], environment: 'all', incident_category: 'general', content_hash: 'c76ed34a', status: 'indexed', chunk_count: 6, created_at: ago(12000), indexed_at: ago(120), error: null },
]
let demoRole: User['role'] = 'SRE_LEAD'
const profile = (): User => ({ id: uid(({ SRE_LEAD: 301, OPERATOR: 302, ADMIN: 303, VIEWER: 304 } as const)[demoRole]), organization_id: org, full_name: demoRole === 'ADMIN' ? 'Morgan Lee' : demoRole === 'OPERATOR' ? 'Sam Rivera' : demoRole === 'VIEWER' ? 'Taylor Reed' : 'Alex Morgan', email: 'alex@opspilot.demo', role: demoRole, is_active: true })
const wait = async () => new Promise(resolve => setTimeout(resolve, 150))
const findIncident = (id: string) => { const item = incidents.find(row => row.id === id); if (!item) throw new Error('Incident not found.'); return item }
const findPlan = (id: string) => { const item = plans.find(row => row.id === id); if (!item) throw new Error('Plan not found.'); return item }
const metricValue = (metric: MetricName, index: number, service: string) => {
  const affected = service === uid(4) || service === uid(3)
  const wave = Math.sin(index / 3) * 0.11
  if (metric === 'error_rate') return affected ? 0.09 + wave / 3 + (index > 14 ? 0.07 : 0) : 0.004 + wave / 100
  if (metric === 'p95' || metric === 'p99' || metric === 'p50') return (affected ? 620 : 120) + index * (affected ? 10 : 1) + wave * 100
  if (metric === 'cpu' || metric === 'memory' || metric === 'database_utilization') return Math.min(1, (affected ? 0.64 : 0.34) + wave)
  return Math.max(0, (affected ? 230 : 310) + Math.sin(index / 2) * 40)
}

export const demo: Gateway = {
  async login(email, password, role) { await wait(); if (!email || !password) throw new Error('Enter an email and password.'); demoRole = role || 'SRE_LEAD'; return { access_token: 'demo-session', refresh_token: 'demo-refresh', expires_in: 3600, user: profile() } },
  async me() { await wait(); return profile() },
  async services() { await wait(); return [...services] },
  async dependencies(id) { await wait(); return dependencyMap[id] || [] },
  async incidents(filters) { await wait(); return incidents.filter(item => (!filters?.status || item.status === filters.status) && (!filters?.severity || item.severity === filters.severity) && (!filters?.search || `${item.title} ${item.description}`.toLowerCase().includes(filters.search.toLowerCase()))) },
  async incident(id) { await wait(); return findIncident(id) },
  async dashboard() { await wait(); return incidents.filter(item => !['RESOLVED', 'CLOSED'].includes(item.status)).reduce<Record<string, number>>((out, item) => { out[item.severity] = (out[item.severity] || 0) + 1; return out }, {}) },
  async history(id) { await wait(); const item = findIncident(id); return [{ kind: 'created', detail: { severity: item.severity }, at: item.first_observed_at }, { kind: 'assignment', detail: { user_id: item.assigned_user_id }, at: ago(45) }, ...(item.resolved_at ? [{ kind: 'resolution', detail: { summary: item.resolution_summary }, at: item.resolved_at }] : [])] },
  async transition(id, status, version, summary) { await wait(); const item = findIncident(id); if (item.version !== version) throw new Error('Incident changed. Refresh and try again.'); incidents = incidents.map(row => row.id === id ? { ...row, status, version: version + 1, resolution_summary: summary || null, resolved_at: status === 'RESOLVED' ? now() : null } : row); return findIncident(id) },
  async investigations(id) { await wait(); const item = demoRuns.get(id); return item ? [{ run_id: item.run_id, status: item.status, created_at: item.created_at, completed_at: item.completed_at }] : [] },
  async investigation(id, runKey) { await wait(); const item = demoRuns.get(id); if (!item || item.run_id !== runKey) throw new Error('Investigation not found.'); return { ...item } },
  async evidence(id, runKey): Promise<InvestigationEvidence> { await wait(); const item = demoRuns.get(id); if (!item || item.run_id !== runKey) throw new Error('Investigation not found.'); return { run_id: runKey, evidence: id === uid(201) ? ev : genericEvidence(id), findings: id === uid(201) ? findings : [{ agent: 'log_agent', summary: genericEvidence(id)[0].summary, evidence_ids: [genericEvidence(id)[0].evidence_id] }], knowledge_references: id === uid(201) ? [{ chunk_id: 'pay-07', source_reference: 'docs/knowledge/payment-gateway.md#recovery' }] : [] } },
  async startInvestigation(id) { await wait(); findIncident(id); const existing = demoRuns.get(id); if (existing && ['running', 'queued'].includes(existing.status)) return { run_id: existing.run_id, status: existing.status }; const next: Investigation = { run_id: crypto.randomUUID(), incident_id: id, status: 'running', report: null, evidence_count: 0, finding_count: 0, knowledge_count: 0, audit_timeline: [{ timestamp: now(), agent: 'supervisor', action: 'PLAN', summary: `Scoped ${findIncident(id).title}.` }], error_summary: null, created_at: now(), completed_at: null }; demoRuns.set(id, next); setTimeout(() => { if (next.status === 'running') { next.status = 'complete'; next.report = { status: 'PROVISIONAL', root_cause: null, reason: 'Independent causal confirmation is still needed.' }; next.evidence_count = 2; next.finding_count = 1; next.completed_at = now(); next.audit_timeline.push({ timestamp: now(), agent: 'verification', action: 'COMPLETE', summary: 'Evidence was cross-checked; the cause remains provisional.' }) } }, 1200); return { run_id: next.run_id, status: next.status } },
  async cancelInvestigation(id, runKey) { await wait(); const item = demoRuns.get(id); if (!item || item.run_id !== runKey) throw new Error('Investigation not found.'); item.status = 'cancelled'; return { status: 'cancelled' } },
  async streamingTicket() { return { ticket: 'demo-ticket', expires_in: 60 } },
  async rca(id) { await wait(); const item = demoRuns.get(id); if (!item || item.status !== 'complete') throw new Error('A completed investigation is required before RCA.'); return id === uid(201) && item.run_id === runId ? rca : genericRCA(id) },
  async plans(id) { await wait(); return plans.filter(item => item.incident_id === id) },
  async propose(id, runKey, hypothesis) { await wait(); const analysis = await demo.rca(id); if (runKey !== analysis.investigation_id || !analysis.hypotheses.some(item => item.hypothesis_id === hypothesis)) throw new Error('Select an investigated hypothesis.'); const item = findIncident(id); const name = services.find(row => row.id === item.service_id)?.name || 'unknown'; const next: Plan = { ...plans[0], id: crypto.randomUUID(), incident_id: id, investigation_id: runKey, idempotency_key: crypto.randomUUID(), status: 'proposed', spec: { ...plans[0].spec, action_type: id === uid(201) ? 'reset_injected_failure' : 'restart_mock_service', target_service_id: item.service_id, target_service_name: name, root_cause_reference: hypothesis, runbook_source_reference: `docs/knowledge/${name}-runbook.md#recovery` }, created_at: now(), proposed_by: profile().id, approved_by: null, rollback_hash: null, rollback_requested_at: null, rollback_requested_by: null, rollback_approved_by: null, execution_result: null, verification: null }; plans = [next, ...plans]; audits[next.id] = [{ plan_id: next.id, actor_id: profile().id, kind: 'proposed', status: 'proposed', detail: {}, at: now() }]; return next },
  async planAction(id, plan, action, reason) {
    await wait(); const current = findPlan(plan.id); if (current.incident_id !== id) throw new Error('Plan not found.');
    const role = profile().role
    if (['approve', 'approve-rollback'].includes(action) && !['ADMIN', 'SRE_LEAD'].includes(role)) throw new Error('Approval permission required.')
    if (['execute', 'rollback', 'request-rollback'].includes(action) && !['ADMIN', 'OPERATOR'].includes(role)) throw new Error('Execution permission required.')
    const allowed: Record<string, string[]> = { 'request-approval': ['proposed'], approve: ['pending_approval'], reject: ['pending_approval'], execute: ['approved'], 'request-rollback': ['completed', 'failed'], 'approve-rollback': ['completed', 'failed'], rollback: ['completed', 'failed'] }
    if (!allowed[action]?.includes(current.status)) throw new Error('Plan state does not allow this action.')
    if (action === 'approve' && current.proposed_by === profile().id) throw new Error('The proposer cannot approve their own action.')
    if (action === 'approve-rollback' && [current.proposed_by, current.rollback_requested_by].includes(profile().id)) throw new Error('A separate human must approve rollback.')
    if (action === 'rollback' && !current.rollback_approved_by) throw new Error('A separate rollback approval is required.')
    if (action === 'reject' && !reason?.trim()) throw new Error('A rejection reason is required.')
    const status = ({ 'request-approval': 'pending_approval', approve: 'approved', reject: 'rejected', execute: 'completed', 'request-rollback': current.status, 'approve-rollback': current.status, rollback: 'rolled_back' } as Record<string, string>)[action]
    const updated: Plan = { ...current, status, approved_by: action === 'approve' ? profile().id : current.approved_by, rollback_requested_at: action === 'request-rollback' ? now() : current.rollback_requested_at, rollback_requested_by: action === 'request-rollback' ? profile().id : current.rollback_requested_by, rollback_approved_by: action === 'approve-rollback' ? profile().id : action === 'request-rollback' ? null : current.rollback_approved_by, rollback_hash: action === 'request-rollback' ? crypto.randomUUID().replaceAll('-', '').padEnd(64, '0') : current.rollback_hash, execution_result: action === 'execute' ? { provider: 'local_simulation', action: current.spec.action_type } : current.execution_result, verification: action === 'execute' ? { status: 'recovered', reasons: [], before: { error_rate: 0.18, p95_ms: 910 }, after: { error_rate: 0.005, p95_ms: 120 } } : current.verification }
    plans = plans.map(row => row.id === current.id ? updated : row)
    audits[current.id] = [...(audits[current.id] || []), { plan_id: current.id, actor_id: profile().id, kind: action, status, detail: reason ? { reason } : {}, at: now() }]
    return updated
  },
  async audit(_id, plan) { await wait(); return audits[plan] || [] },
  async report(id): Promise<IncidentReport> { await wait(); const incident = findIncident(id), analysis = await demo.rca(id), relatedPlans = plans.filter(item => item.incident_id === id); return { incident_id: id, investigation_id: analysis.investigation_id, summary: { title: incident.title, description: incident.description, severity: incident.severity, status: incident.status }, timeline: analysis.timeline, affected_services: analysis.dependencies, investigation_findings: analysis.findings, ranked_hypotheses: analysis.hypotheses, supporting_evidence: id === uid(201) ? ev : genericEvidence(id), knowledge_references: id === uid(201) ? [{ chunk_id: 'pay-07' }] : [], recommended_remediation: relatedPlans.map(item => item.spec), executed_actions: relatedPlans.flatMap(item => audits[item.id] || []), recovery_verification: relatedPlans.map(item => ({ plan_id: item.id, result: item.verification })), lessons_learned: ['The leading cause remains provisional until independent evidence confirms it.'], prevention_recommendations: analysis.hypotheses[0]?.missing_evidence.map(item => `Collect ${item.toLowerCase()}.`) || [], epistemic_status: analysis.epistemic_status } },
  async documents() { await wait(); return [...documents] },
  async document(id) { await wait(); const item = documents.find(row => row.document_id === id); if (!item) throw new Error('Document not found.'); return item },
  async upload(input) { await wait(); if (documents.some(item => item.document_id === input.document_id)) throw new Error('Document ID already exists.'); const item: Document = { document_id: input.document_id, version: 'v1', title: input.title, file_path: input.file_path, doc_type: input.doc_type, service_names: input.service_names, environment: 'all', incident_category: 'general', content_hash: crypto.randomUUID(), status: 'indexed', chunk_count: Math.max(1, Math.ceil(input.file.size / 1000)), created_at: now(), indexed_at: now(), error: null }; documents = [item, ...documents]; return item },
  async reindex(id) { await wait(); const item = await demo.document(id); const updated = { ...item, indexed_at: now(), status: 'indexed' }; documents = documents.map(row => row.document_id === id ? updated : row); return updated },
  async deleteDocument(id) { await wait(); documents = documents.filter(item => item.document_id !== id) },
  async searchKnowledge(text) { await wait(); const matches = documents.filter(item => `${item.title} ${item.service_names.join(' ')} ${item.incident_category}`.toLowerCase().includes(text.toLowerCase())); return { results: matches.map((item, index) => ({ document_id: item.document_id, chunk_id: `${item.document_id}-1`, file_path: item.file_path, header_path: 'Recovery', doc_type: item.doc_type, service_names: item.service_names, version: item.version, source_reference: `${item.file_path}#recovery`, content: `${item.title}: investigate the affected service, compare error rate and latency, and verify recovery.`, relevance_score: 0.91 - index * 0.08 })), context: matches.map(item => item.title).join('\n') } },
  async logs(service) { await wait(); return Array.from({ length: 14 }, (_, i): Log => ({ timestamp: ago(i * 3 + 2), severity: i % 4 === 0 ? 'ERROR' : 'WARN', service: services.find(item => item.id === service)?.name || 'payment', environment: 'development', request_id: `req-${1000 + i}`, trace_id: i % 3 === 0 ? 'a'.repeat(32) : null, route: '/api/payments/authorize', operation: 'authorize', status_code: i % 4 === 0 ? 500 : 504, error_type: i % 4 === 0 ? 'GatewayTimeout' : null, duration_ms: 780 + i * 11 })) },
  async metric(service, name): Promise<MetricResult> { await wait(); return { metric: name, series: [{ dependency: null, samples: Array.from({ length: 24 }, (_, i) => ({ timestamp: ago((23 - i) * 3), value: metricValue(name, i, service) })) }] } },
  async errors() { await wait(); return { by_type: { GatewayTimeout: 74, AuthorizationFailure: 29, ConnectionReset: 11 }, scanned_errors: 114, sample_limit_reached: false } },
  async health(service) { await wait(); return { state: service === uid(4) ? 'degraded' : 'healthy', error_rate: service === uid(4) ? 0.184 : 0.006, throughput: 245 } },
  async trace(_service, traceId): Promise<{ trace_id: string; spans: Trace['spans']; truncated: boolean }> { await wait(); return { trace_id: traceId, truncated: false, spans: [{ span_id: 'b'.repeat(16), parent_span_id: null, service: 'order', operation: 'POST /orders', started_at: ago(4), duration_ms: 1040, status: 'ERROR', attributes: { 'http.status_code': 500 } }, { span_id: 'c'.repeat(16), parent_span_id: 'b'.repeat(16), service: 'payment', operation: 'authorize', started_at: ago(4), duration_ms: 910, status: 'ERROR', attributes: { 'http.status_code': 504 } }] } },
  async stream(id, _run, onEvent, signal) { const events = id === uid(201) ? activity : [{ timestamp: now(), agent: 'log_agent', action: 'EVIDENCE', summary: genericEvidence(id)[0].summary }]; for (const event of events) { if (signal.aborted) break; await wait(); onEvent(event) } },
}
