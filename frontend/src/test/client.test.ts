import { afterEach, describe, expect, it, vi } from 'vitest'
import { getSession, request, saveSession } from '../api/client'
import type { Session } from '../api/types'

const session: Session = { access_token: 'old-token', refresh_token: 'refresh-one', expires_in: 900, user: { id: 'user', organization_id: 'org', full_name: 'Tester', email: 'test@example.org', role: 'VIEWER', is_active: true } }
afterEach(() => { vi.unstubAllGlobals(); saveSession(null) })
describe('typed API client', () => {
  it('refreshes once after unauthorized response and retries the request', async () => {
    saveSession(session)
    const fetcher = vi.fn().mockResolvedValueOnce(new Response('{}', { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ...session, access_token: 'new-token', refresh_token: 'refresh-two' }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), { status: 200 }))
    vi.stubGlobal('fetch', fetcher)
    expect(await request<{ ok: boolean }>('/services')).toEqual({ ok: true })
    expect(fetcher).toHaveBeenCalledTimes(3)
    expect((fetcher.mock.calls[2][1] as RequestInit).headers).toHaveProperty('get')
    expect(((fetcher.mock.calls[2][1] as RequestInit).headers as Headers).get('Authorization')).toBe('Bearer new-token')
    expect(getSession()?.refresh_token).toBe('refresh-two')
  })
  it('returns backend problem details without exposing a token', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'Access denied' }), { status: 403 })))
    await expect(request('/incidents')).rejects.toThrow('Access denied')
  })
})
