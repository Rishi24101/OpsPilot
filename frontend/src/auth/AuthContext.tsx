import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { api } from '../api/data'
import { fixtureMode, getSession, saveSession, setUnauthorizedHandler } from '../api/client'
import type { Role, Session, User } from '../api/types'

type AuthContextValue = { user: User | null; login: (email: string, password: string, role?: Role) => Promise<void>; logout: () => void; loading: boolean }
const Context = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(() => getSession())
  const [user, setUser] = useState<User | null>(() => getSession()?.user || null)
  const [loading, setLoading] = useState(Boolean(getSession()))
  useEffect(() => {
    setUnauthorizedHandler(() => { saveSession(null); setSession(null); setUser(null) })
    return () => setUnauthorizedHandler(null)
  }, [])
  useEffect(() => {
    if (!session) return
    let active = true
    api.me().then(value => { if (active) setUser(value) }).catch(() => { if (active && !fixtureMode) { saveSession(null); setSession(null); setUser(null) } }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [session])
  const value = useMemo<AuthContextValue>(() => ({
    user, loading,
    login: async (email, password, role) => { const next = await api.login(email, password, role); saveSession(next); setSession(next); setUser(next.user); setLoading(false) },
    logout: () => { saveSession(null); setSession(null); setUser(null) },
  }), [user, loading])
  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useAuth() { const value = useContext(Context); if (!value) throw new Error('AuthProvider is required'); return value }
export function can(role: Role | undefined, capability: 'manage' | 'investigate' | 'approve' | 'execute' | 'knowledge') {
  if (!role) return false
  if (role === 'ADMIN') return true
  if (capability === 'approve') return role === 'SRE_LEAD'
  if (capability === 'execute') return role === 'OPERATOR'
  if (capability === 'knowledge') return role === 'SRE_LEAD'
  return role === 'SRE_LEAD' || role === 'OPERATOR'
}
export function Protected({ children, capability }: { children: ReactNode; capability?: 'manage' | 'investigate' | 'approve' | 'execute' | 'knowledge' }) {
  const { user, loading } = useAuth()
  const location = useLocation()
  if (loading) return <div className="flex min-h-screen items-center justify-center text-slate-400">Checking session…</div>
  if (!user) return <Navigate to="/login" state={{ from: location.pathname }} replace />
  if (capability && !can(user.role, capability)) return <Navigate to="/unauthorized" replace />
  return <>{children}</>
}
