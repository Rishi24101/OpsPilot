import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FlaskConical, Play } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { demoScenarios, injectDemoScenario } from '../api/data'
import { can, useAuth } from '../auth/AuthContext'
import { Badge, Button, Card, ErrorState, Loading, PageHead } from '../components/ui'

export function DemoScenariosPage() {
  const navigate = useNavigate()
  const cache = useQueryClient()
  const { user } = useAuth()
  const scenarios = useQuery({ queryKey: ['demo-scenarios'], queryFn: demoScenarios })
  const inject = useMutation({
    mutationFn: (key: string) => injectDemoScenario(key, crypto.randomUUID()),
    onSuccess: result => {
      void cache.invalidateQueries({ queryKey: ['incidents'] })
      void cache.invalidateQueries({ queryKey: ['services'] })
      void cache.invalidateQueries({ queryKey: ['shell-incidents'] })
      navigate(`/incidents/${result.incident_id}`)
    },
  })
  return <>
    <PageHead eyebrow="Standalone demonstration" title="Failure scenarios" description="Inject a correlated fictional failure, then follow its signals through investigation, RCA and human-approved recovery." action={<Badge tone="amber">In-memory demo</Badge>}/>
    <Card className="mb-5 p-5 text-xs text-muted">These operations affect only the in-memory demo runtime. Use distinct demo roles for proposal, approval and execution. Restarting the backend clears all demo incidents and plans.</Card>
    {scenarios.isLoading ? <Loading/> : scenarios.error ? <ErrorState error={scenarios.error}/> : <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">{scenarios.data?.map(item => <Card key={item.key} className="flex flex-col p-5"><div className="mb-4 flex items-center gap-2"><FlaskConical size={17} className="text-[var(--accent)]"/><Badge tone={item.severity === 'P1' ? 'red' : 'amber'}>{item.severity}</Badge></div><h2 className="text-sm font-bold">{item.title}</h2><p className="mt-2 flex-1 text-xs text-muted">{item.cause} · {item.service} service</p>{can(user?.role, 'manage') && <Button className="mt-5" disabled={inject.isPending} onClick={() => inject.mutate(item.key)}><Play size={14}/> Inject failure</Button>}</Card>)}</div>}
    {inject.error && <p role="alert" className="mt-4 text-xs text-red-300">{inject.error.message}</p>}
    <p className="mt-5 text-xs text-muted">Already have an incident? <Link to="/incidents" className="font-bold text-[var(--accent)]">Open the incident queue</Link>.</p>
  </>
}
