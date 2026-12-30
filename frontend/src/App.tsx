import { lazy, Suspense, useEffect, useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Activity, Bell, BookOpen, Boxes, ChartNoAxesCombined, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, FileText, LayoutDashboard, LogOut, Menu, Moon, Search, Settings, ShieldCheck, Sun, Workflow } from 'lucide-react'
import { Link, NavLink, Navigate, Outlet, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { api } from './api/data'
import { backendDemoMode, demoMode } from './api/client'
import { AuthProvider, Protected, useAuth } from './auth/AuthContext'
import { Badge, Loading, time } from './components/ui'

const LoginPage = lazy(() => import('./pages/LoginPage').then(module => ({ default: module.LoginPage })))
const OverviewPage = lazy(() => import('./pages/OverviewPage').then(module => ({ default: module.OverviewPage })))
const IncidentsPage = lazy(() => import('./pages/IncidentsPage').then(module => ({ default: module.IncidentsPage })))
const IncidentDetailPage = lazy(() => import('./pages/IncidentsPage').then(module => ({ default: module.IncidentDetailPage })))
const ObservabilityPage = lazy(() => import('./pages/ObservabilityPage').then(module => ({ default: module.ObservabilityPage })))
const TopologyPage = lazy(() => import('./pages/TopologyPage').then(module => ({ default: module.TopologyPage })))
const InvestigationPage = lazy(() => import('./pages/InvestigationPage').then(module => ({ default: module.InvestigationPage })))
const InvestigationIndexPage = lazy(() => import('./pages/InvestigationPage').then(module => ({ default: module.InvestigationIndexPage })))
const RCAPage = lazy(() => import('./pages/RCAPage').then(module => ({ default: module.RCAPage })))
const RemediationPage = lazy(() => import('./pages/RemediationPage').then(module => ({ default: module.RemediationPage })))
const KnowledgePage = lazy(() => import('./pages/KnowledgePage').then(module => ({ default: module.KnowledgePage })))
const ReportsPage = lazy(() => import('./pages/ReportsPage').then(module => ({ default: module.ReportsPage })))
const SettingsPage = lazy(() => import('./pages/SettingsPage').then(module => ({ default: module.SettingsPage })))
const DemoScenariosPage = lazy(() => import('./pages/DemoScenariosPage').then(module => ({ default: module.DemoScenariosPage })))

const nav = [
  { label: 'Overview', to: '/overview', icon: LayoutDashboard },
  { label: 'Incidents', to: '/incidents', icon: Activity },
  { label: 'Observability', to: '/observability', icon: ChartNoAxesCombined },
  { label: 'Service topology', to: '/topology', icon: Workflow },
  { label: 'Investigations', to: '/investigations', icon: Boxes },
  { label: 'Remediation', to: '/remediation', icon: ShieldCheck },
  { label: 'Knowledge base', to: '/knowledge', icon: BookOpen },
  { label: 'Reports', to: '/reports', icon: FileText },
]

function Shell() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('opspilot.sidebar') === 'true')
  const [theme, setTheme] = useState(() => localStorage.getItem('opspilot.theme') || 'dark')
  const [search, setSearch] = useState('')
  const [searchOpen, setSearchOpen] = useState(false)
  const [noticeOpen, setNoticeOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [environment, setEnvironment] = useState('all')
  const incidents = useQuery({ queryKey: ['shell-incidents'], queryFn: () => api.incidents(), refetchInterval: 30_000 })
  const services = useQuery({ queryKey: ['shell-services'], queryFn: api.services, staleTime: 60_000 })
  useEffect(() => { document.documentElement.classList.toggle('light', theme === 'light'); localStorage.setItem('opspilot.theme', theme) }, [theme])
  useEffect(() => { localStorage.setItem('opspilot.sidebar', String(collapsed)) }, [collapsed])
  useEffect(() => { setNoticeOpen(false); setProfileOpen(false) }, [location.pathname])
  const showActive = localStorage.getItem('opspilot.alerts') !== 'false'
  const showRecovery = localStorage.getItem('opspilot.recovery') !== 'false'
  const active = showActive ? incidents.data?.filter(item => !['RESOLVED', 'CLOSED'].includes(item.status)) || [] : []
  const recentRecovery = showRecovery ? incidents.data?.filter(item => ['RESOLVED', 'CLOSED'].includes(item.status)).slice(0, 2) || [] : []
  const submitSearch = (event: FormEvent) => { event.preventDefault(); navigate(`/incidents?search=${encodeURIComponent(search.trim())}`) }
  return <div className="app-shell">
    <aside className={`sidebar ${collapsed ? 'collapsed' : ''}`} aria-label="Primary navigation">
      <div className="flex h-[70px] items-center gap-3 border-b border-[#25364b] px-5">
        <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[#6de2d1] text-[#092720]"><Activity size={20} strokeWidth={3}/></div>
        {!collapsed && <div className="hide-collapsed"><div className="brand text-[19px] font-bold leading-none text-white light:text-slate-900">OpsPilot<span className="text-[#6de2d1]">.</span></div><div className="mt-1 text-[9px] font-bold uppercase tracking-[.21em] text-slate-500">Incident intelligence</div></div>}
      </div>
      <div className="sidebar-section">Workspace</div>
      <nav className="mt-2 flex-1 overflow-y-auto" aria-label="Workspace">
        {backendDemoMode && <NavLink to="/demo" className={({ isActive }) => `sidebar-link ${isActive ? 'active' : ''}`} title="Failure scenarios"><Activity size={18}/><span className="hide-collapsed">Failure scenarios</span></NavLink>}
        {nav.map(item => <NavLink key={item.to} to={item.to} className={({ isActive }) => `sidebar-link ${isActive ? 'active' : ''}`} title={item.label}><item.icon size={18} className="shrink-0"/><span className="hide-collapsed">{item.label}</span></NavLink>)}
        <div className="sidebar-section mt-4">Account</div>
        <NavLink to="/settings" className={({ isActive }) => `sidebar-link ${isActive ? 'active' : ''}`} title="Settings"><Settings size={18}/><span className="hide-collapsed">Settings</span></NavLink>
      </nav>
      <div className="border-t border-[#25364b] p-3"><button className="sidebar-link w-[calc(100%-8px)]" onClick={() => setCollapsed(!collapsed)} aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}>{collapsed ? <ChevronRight size={18}/> : <ChevronLeft size={18}/>}<span className="hide-collapsed">Collapse sidebar</span></button></div>
    </aside>
    <div className="content-shell">
      <header className="topbar">
        <div className="flex min-w-0 items-center gap-3"><Menu size={18} className="text-muted md:hidden"/><div className="hide-mobile text-xs font-bold uppercase tracking-[.1em] text-muted">Operations <span className="mx-2">/</span> <span className="text-[var(--text)]">{nav.find(item => location.pathname.startsWith(item.to))?.label || 'Workspace'}</span></div></div>
        <form onSubmit={submitSearch} className="relative hidden w-full max-w-sm lg:block"><Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted"/><input aria-label="Global search" value={search} onChange={event => setSearch(event.target.value)} className="input pl-9" placeholder="Search incidents…"/><kbd className="absolute right-3 top-1/2 -translate-y-1/2 rounded border border-[var(--line)] px-1.5 py-0.5 text-[10px] text-muted">↵</kbd></form>
        <div className="flex shrink-0 items-center gap-2">
          <button onClick={() => setSearchOpen(!searchOpen)} className="btn btn-ghost !p-2 lg:hidden" aria-label="Open global search"><Search size={18}/></button>
          {demoMode && <Badge tone="amber">Demo mode</Badge>}
          <label className="hide-mobile sr-only" htmlFor="environment">Environment</label><select id="environment" aria-label="Environment" className="input hide-mobile !w-auto !min-h-9 !py-1" value={environment} onChange={event => setEnvironment(event.target.value)}><option value="all">All environments</option>{[...new Set(services.data?.map(item => item.environment) || [])].map(item => <option key={item}>{item}</option>)}</select>
          <button onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} className="btn btn-ghost !p-2" aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}>{theme === 'dark' ? <Sun size={18}/> : <Moon size={18}/>}</button>
          <div className="relative"><button onClick={() => { setNoticeOpen(!noticeOpen); setProfileOpen(false) }} className="btn btn-ghost relative !p-2" aria-label="Notifications" aria-expanded={noticeOpen}><Bell size={18}/>{active.length > 0 && <span className="absolute right-1 top-1 h-2 w-2 rounded-full bg-red-400"/>}</button>{noticeOpen && <div className="surface absolute right-0 top-11 z-50 w-[320px] p-4 shadow-xl"><div className="mb-3 flex items-center justify-between"><strong className="text-sm">Incident updates</strong><Badge tone="red">{active.length}</Badge></div>{active.slice(0, 5).map(item => <Link key={item.id} to={`/incidents/${item.id}`} className="block border-t border-[var(--line)] py-3 text-xs hover:text-[var(--accent)]"><span className="font-bold">{item.severity}</span> · {item.title}<div className="mt-1 text-muted">{time(item.first_observed_at)}</div></Link>)}{recentRecovery.map(item => <Link key={item.id} to={`/incidents/${item.id}`} className="block border-t border-[var(--line)] py-3 text-xs hover:text-[var(--accent)]"><Badge tone="green">Recovered</Badge> {item.title}</Link>)}{!active.length && !recentRecovery.length && <p className="text-xs text-muted">No updates match your preferences.</p>}</div>}</div>
          <div className="relative"><button onClick={() => { setProfileOpen(!profileOpen); setNoticeOpen(false) }} className="flex items-center gap-2 rounded-lg p-1 hover:bg-[var(--panel2)]" aria-label="User profile" aria-expanded={profileOpen}><span className="grid h-8 w-8 place-items-center rounded-full bg-[#235a64] text-xs font-bold text-[#b5f4e9]">{user?.full_name.split(' ').map(part => part[0]).join('').slice(0, 2)}</span><ChevronDown size={13} className="hide-mobile text-muted"/></button>{profileOpen && <div className="surface absolute right-0 top-11 z-50 w-56 p-2 shadow-xl"><div className="border-b border-[var(--line)] p-2"><div className="text-xs font-bold">{user?.full_name}</div><div className="text-[11px] text-muted">{user?.role}</div></div><Link className="sidebar-link !m-0" to="/settings"><Settings size={16}/> Settings</Link><button className="sidebar-link !m-0 w-full" onClick={() => { logout(); navigate('/login') }}><LogOut size={16}/> Sign out</button></div>}</div>
        </div>
      </header>{searchOpen && <form onSubmit={event => { submitSearch(event); setSearchOpen(false) }} className="border-b border-[var(--line)] p-3 lg:hidden"><input autoFocus aria-label="Global search" className="input" value={search} onChange={event => setSearch(event.target.value)} placeholder="Search incidents…"/></form>}
      <main className="main"><Outlet context={{ environment }}/></main>
      <footer className="px-8 pb-6 text-[11px] text-muted">OpsPilot · Evidence first, human controlled <span className="float-right">{demoMode ? 'Fictional demo data' : 'Live API data'}</span></footer>
    </div>
  </div>
}

function Unauthorized() { return <div className="grid min-h-screen place-items-center px-4"><div className="surface max-w-md p-8 text-center"><ShieldCheck className="mx-auto mb-4 text-amber-400" size={35}/><h1 className="text-2xl font-bold">Access restricted</h1><p className="mt-2 text-sm text-muted">Your role does not permit this action. Contact your organization administrator if you need access.</p><Link to="/overview" className="btn btn-secondary mt-5">Back to overview</Link></div></div> }
function NotFound() { return <div className="state min-h-[70vh]"><CircleHelp size={30}/><h1 className="text-xl font-bold">Page not found</h1><Link to="/overview" className="btn btn-secondary">Back to overview</Link></div> }

export function App() { return <AuthProvider><Suspense fallback={<Loading/>}><Routes>
  <Route path="/login" element={<LoginPage/>}/><Route path="/unauthorized" element={<Unauthorized/>}/>
  <Route element={<Protected><Shell/></Protected>}>
    <Route path="/overview" element={<OverviewPage/>}/><Route path="/incidents" element={<IncidentsPage/>}/><Route path="/incidents/:id" element={<IncidentDetailPage/>}/>
    <Route path="/observability" element={<ObservabilityPage/>}/><Route path="/topology" element={<TopologyPage/>}/>
    <Route path="/investigations" element={<InvestigationIndexPage/>}/><Route path="/incidents/:id/investigation" element={<InvestigationPage/>}/>
    <Route path="/incidents/:id/rca" element={<RCAPage/>}/><Route path="/remediation" element={<RemediationPage/>}/>
    <Route path="/knowledge" element={<KnowledgePage/>}/><Route path="/reports" element={<ReportsPage/>}/><Route path="/settings" element={<SettingsPage/>}/>
    {backendDemoMode && <Route path="/demo" element={<DemoScenariosPage/>}/>}
  </Route>
  <Route path="/" element={<Navigate to="/overview" replace/>}/><Route path="*" element={<NotFound/>}/>
</Routes></Suspense></AuthProvider> }
