import { useState, type FormEvent } from 'react'
import { Activity, ArrowRight, LockKeyhole, ShieldCheck, Workflow } from 'lucide-react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { demoMode } from '../api/client'
import type { Role } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { Button } from '../components/ui'

export function LoginPage() {
  const { user, login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [email, setEmail] = useState(demoMode ? 'alex@opspilot.demo' : '')
  const [password, setPassword] = useState(demoMode ? 'demo' : '')
  const [role, setRole] = useState<Role>('SRE_LEAD')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  if (user) return <Navigate to="/overview" replace/>
  const submit = async (event: FormEvent) => {
    event.preventDefault(); setPending(true); setError('')
    try { await login(email, password, role); navigate((location.state as { from?: string } | null)?.from || '/overview', { replace: true }) }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Sign in failed.') }
    finally { setPending(false) }
  }
  return <div className="min-h-screen bg-[#081322] lg:grid lg:grid-cols-[1.1fr_.9fr]">
    <div className="relative hidden overflow-hidden border-r border-[#24354a] bg-[#0c1b2b] px-[9%] py-14 lg:flex lg:flex-col lg:justify-between">
      <div className="absolute -left-32 top-24 h-80 w-80 rounded-full bg-[#36c1b2]/10 blur-3xl"/><div className="absolute bottom-0 right-0 h-96 w-96 rounded-full bg-blue-500/10 blur-3xl"/>
      <div className="relative flex items-center gap-3"><div className="grid h-11 w-11 place-items-center rounded-xl bg-[#6de2d1] text-[#092720]"><Activity size={24} strokeWidth={3}/></div><span className="brand text-2xl font-bold text-white">OpsPilot<span className="text-[#6de2d1]">.</span></span></div>
      <div className="relative max-w-xl"><div className="mb-8 inline-flex items-center gap-2 rounded-full border border-[#3d6f71] bg-[#173b42] px-4 py-2 text-[11px] font-bold uppercase tracking-[.16em] text-[#80e8d8]"><span className="h-2 w-2 rounded-full bg-[#6de2d1]"/> Your command center for reliability</div><h1 className="text-5xl font-bold leading-[1.12] tracking-tight text-white xl:text-6xl">Make every incident <span className="text-[#6de2d1]">explainable.</span></h1><p className="mt-6 max-w-lg text-lg leading-relaxed text-slate-400">Bring telemetry, evidence and human decisions into one clear operational workspace.</p><div className="mt-12 grid max-w-lg grid-cols-2 gap-4"><div className="rounded-2xl border border-[#2a4257] bg-[#13283b]/70 p-5"><Workflow className="mb-4 text-[#6de2d1]" size={23}/><strong className="block text-sm text-white">Evidence first</strong><p className="mt-2 text-xs leading-relaxed text-slate-400">Connect signals to causes with cited findings.</p></div><div className="rounded-2xl border border-[#2a4257] bg-[#13283b]/70 p-5"><ShieldCheck className="mb-4 text-[#6de2d1]" size={23}/><strong className="block text-sm text-white">Human controlled</strong><p className="mt-2 text-xs leading-relaxed text-slate-400">Review and approve every remediation step.</p></div></div></div>
      <p className="relative text-xs text-slate-500">OpsPilot · Incident intelligence platform</p>
    </div>
    <div className="flex min-h-screen items-center justify-center px-5 py-12"><div className="w-full max-w-[410px]"><div className="mb-12 flex items-center gap-3 lg:hidden"><Activity className="text-[#6de2d1]"/><span className="brand text-2xl font-bold text-white">OpsPilot.</span></div><div className="mb-7"><div className="eyebrow">Secure workspace</div><h2 className="text-3xl font-bold text-white">Welcome back</h2><p className="mt-2 text-sm text-slate-400">Sign in to monitor and investigate your services.</p></div>{demoMode && <div className="mb-5 rounded-xl border border-amber-600/50 bg-amber-500/10 p-3 text-xs text-amber-200"><strong>Demo Mode</strong> · Fictional data. Choose a role to preview access controls.</div>}
      <form onSubmit={submit} className="space-y-5"><label className="block text-xs font-bold text-slate-300">Work email<input className="input mt-2" type="email" value={email} onChange={event => setEmail(event.target.value)} autoComplete="username" required placeholder="you@company.com"/></label><label className="block text-xs font-bold text-slate-300">Password<input className="input mt-2" type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="current-password" required placeholder="Enter your password"/></label>{demoMode && <label className="block text-xs font-bold text-slate-300">Preview role<select className="input mt-2" value={role} onChange={event => setRole(event.target.value as Role)}><option value="SRE_LEAD">SRE Lead</option><option value="OPERATOR">Operator</option><option value="ADMIN">Admin</option><option value="VIEWER">Viewer</option></select></label>}{error && <div role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs text-red-300">{error}</div>}<Button type="submit" className="w-full !py-3" disabled={pending}><LockKeyhole size={15}/>{pending ? 'Signing in…' : 'Sign in to OpsPilot'}<ArrowRight size={15}/></Button></form><p className="mt-8 text-center text-xs text-slate-500">Access is managed by your organization.</p></div></div>
  </div>
}
