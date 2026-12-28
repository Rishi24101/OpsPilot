import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Incident, Plan, RCA, Service, Session } from '../api/types'
import { saveSession } from '../api/client'
import { AuthProvider } from '../auth/AuthContext'
import { IncidentsPage } from '../pages/IncidentsPage'
import { RemediationPage } from '../pages/RemediationPage'

const mocks = vi.hoisted(() => ({ incidents: vi.fn(), services: vi.fn(), plans: vi.fn(), rca: vi.fn(), planAction: vi.fn(), audit: vi.fn() }))
vi.mock('../api/data', () => ({ api: { ...mocks, me: vi.fn(async () => ({ id: 'lead', organization_id: 'org', full_name: 'Lead User', email: 'lead@example.test', role: 'SRE_LEAD', is_active: true })) } }))

const incident = { id: 'incident-1', service_id: 'service-1', title: 'Payment authorization failures', description: 'Gateway timeout', severity: 'P1', status: 'INVESTIGATING', assigned_user_id: null, first_observed_at: new Date().toISOString(), last_observed_at: new Date().toISOString(), resolved_at: null, resolution_summary: null, version: 1 } as Incident
const service = { id: 'service-1', name: 'payment', environment: 'development', description: 'Payments', criticality: 'critical', owner: 'Payments', health: 'degraded', deployment_version: '1.0', active: true } as Service
const plan = { id: 'plan-1', incident_id: incident.id, organization_id: 'org', investigation_id: 'run-1', idempotency_key: 'key', status: 'pending_approval', plan_hash: 'a'.repeat(64), proposed_by: 'other', approved_by: null, rollback_requested_at: null, rollback_requested_by: null, rollback_approved_by: null, rollback_hash: null, execution_result: null, verification: null, created_at: new Date().toISOString(), spec: { action_type: 'reset_injected_failure', target_service_id: service.id, target_service_name: 'payment', parameters: {}, root_cause_reference: 'reported-1', runbook_chunk_id: 'chunk-1', runbook_source_reference: 'runbook.md#recovery', expected_outcome: 'Clear injected fault', required_permissions: ['remediation:approve'], risk_level: 'high', prerequisites: ['Review evidence'], verification_steps: ['Check error rate'], rollback_plan: 'Restore snapshot' } } as Plan
const rca = { incident_id: incident.id, investigation_id: 'run-1', hypotheses: [{ hypothesis_id: 'reported-1' }] } as RCA
const session: Session = { access_token: 'fake', refresh_token: 'fake', expires_in: 900, user: { id: 'lead', organization_id: 'org', full_name: 'Lead User', email: 'lead@example.test', role: 'SRE_LEAD', is_active: true } }
function wrap(path: string, element: React.ReactNode) { return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={[path]}><AuthProvider><Routes><Route element={<Outlet context={{ environment: 'all' }}/>}> <Route path="/incidents" element={element}/><Route path="/remediation" element={element}/></Route></Routes></AuthProvider></MemoryRouter></QueryClientProvider>) }

beforeEach(() => { saveSession(session); mocks.incidents.mockReset().mockImplementation(async (filters?: { search?: string }) => !filters?.search || incident.title.toLowerCase().includes(filters.search.toLowerCase()) ? [incident] : []); mocks.services.mockReset().mockResolvedValue([service]); mocks.plans.mockReset().mockResolvedValue([plan]); mocks.rca.mockReset().mockResolvedValue(rca); mocks.audit.mockReset().mockResolvedValue([]); mocks.planAction.mockReset().mockResolvedValue({ ...plan, status: 'approved' }) })
describe('primary frontend flows', () => {
  it('filters incidents using the backend search contract', async () => {
    wrap('/incidents', <IncidentsPage/>)
    expect(await screen.findByText(incident.title)).toBeInTheDocument()
    fireEvent.change(screen.getByRole('textbox', { name: /search incidents/i }), { target: { value: 'missing' } })
    fireEvent.submit(screen.getByRole('textbox', { name: /search incidents/i }).closest('form')!)
    expect(await screen.findByText('No matching incidents')).toBeInTheDocument()
    expect(mocks.incidents).toHaveBeenCalledWith(expect.objectContaining({ search: 'missing' }))
  })
  it('requires explicit target confirmation before approving a plan', async () => {
    wrap('/remediation?incident=incident-1', <RemediationPage/>)
    fireEvent.click(await screen.findByRole('button', { name: 'Approve plan' }))
    const confirm = screen.getByRole('button', { name: 'Confirm approve plan' })
    expect(confirm).toBeDisabled()
    fireEvent.change(screen.getByRole('textbox', { name: 'Type target service to confirm' }), { target: { value: 'payment' } })
    expect(confirm).toBeEnabled()
    fireEvent.click(confirm)
    await waitFor(() => expect(mocks.planAction).toHaveBeenCalledWith(incident.id, plan, 'approve', ''))
  })
})
