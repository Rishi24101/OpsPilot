import type { Session } from './types'

export const fixtureMode = import.meta.env.VITE_DATA_MODE === 'demo'
export const backendDemoMode = import.meta.env.VITE_DATA_MODE === 'backend-demo'
export const demoMode = fixtureMode || backendDemoMode
export const apiBase = import.meta.env.VITE_API_BASE || '/api/v1'
const KEY = 'opspilot.session'
let unauthorized: (() => void) | null = null
let refreshing: Promise<Session> | null = null

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}

export function setUnauthorizedHandler(handler: (() => void) | null) { unauthorized = handler }
export function getSession(): Session | null {
  try { const raw = sessionStorage.getItem(KEY); return raw ? JSON.parse(raw) as Session : null } catch { return null }
}
export function saveSession(session: Session | null) {
  if (session) sessionStorage.setItem(KEY, JSON.stringify(session))
  else sessionStorage.removeItem(KEY)
}

async function parse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string; title?: string }
    throw new ApiError(response.status, body.detail || body.title || `Request failed (${response.status})`)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

async function renew(): Promise<Session> {
  if (refreshing) return refreshing
  const token = getSession()?.refresh_token
  if (!token) throw new ApiError(401, 'Your session has expired.')
  refreshing = fetch(`${apiBase}/auth/refresh`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: token }),
  }).then(parse<Session>).then(session => { saveSession(session); return session }).finally(() => { refreshing = null })
  return refreshing
}

export async function request<T>(path: string, options: RequestInit = {}, retry = true): Promise<T> {
  const session = getSession()
  const headers = new Headers(options.headers)
  if (session) headers.set('Authorization', `Bearer ${session.access_token}`)
  if (options.body && !(options.body instanceof FormData) && !(options.body instanceof Blob) && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(`${apiBase}${path}`, { ...options, headers, cache: 'no-store' })
  if (response.status === 401 && retry && path !== '/auth/login' && path !== '/auth/refresh') {
    try { await renew(); return request<T>(path, options, false) }
    catch { saveSession(null); unauthorized?.(); throw new ApiError(401, 'Your session has expired. Please sign in again.') }
  }
  return parse<T>(response)
}

export function json(method: string, body?: unknown): RequestInit { return { method, body: body === undefined ? undefined : JSON.stringify(body) } }
export function query(params: Record<string, string | number | undefined>): string {
  const url = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => { if (value !== undefined && value !== '') url.set(key, String(value)) })
  const text = url.toString()
  return text ? `?${text}` : ''
}
