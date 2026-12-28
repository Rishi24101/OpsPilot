import type { ReactNode } from 'react'
import { AlertCircle, Inbox, LoaderCircle } from 'lucide-react'

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) { return <section className={`surface ${className}`}>{children}</section> }
export function Badge({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'red' | 'amber' | 'green' | 'blue' | 'purple' }) { return <span className={`badge badge-${tone}`}>{children}</span> }
export function Button({ children, variant = 'primary', className = '', ...props }: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'danger' | 'ghost' }) { return <button className={`btn btn-${variant} ${className}`} {...props}>{children}</button> }
export function PageHead({ eyebrow, title, description, action }: { eyebrow: string; title: string; description?: string; action?: ReactNode }) { return <div className="mb-7 flex flex-wrap items-end justify-between gap-4"><div><p className="eyebrow">{eyebrow}</p><h1 className="page-title">{title}</h1>{description && <p className="mt-2 max-w-3xl text-sm text-muted">{description}</p>}</div>{action}</div> }
export function Loading({ label = 'Loading data…' }: { label?: string }) { return <div className="state"><LoaderCircle className="animate-spin" size={22}/>{label}</div> }
export function Empty({ title, description }: { title: string; description?: string }) { return <div className="state"><Inbox size={24}/><strong>{title}</strong>{description && <span>{description}</span>}</div> }
export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) { return <div className="state text-red-300"><AlertCircle size={24}/><strong>Unable to load this view</strong><span>{error instanceof Error ? error.message : 'Please try again.'}</span>{retry && <Button variant="secondary" onClick={retry}>Retry</Button>}</div> }
export function time(value: string | null | undefined) { return value ? new Date(value).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—' }
export function number(value: number | null | undefined, digits = 0) { return value === null || value === undefined ? '—' : Intl.NumberFormat(undefined, { maximumFractionDigits: digits }).format(value) }
export function severityTone(value: string): 'red' | 'amber' | 'blue' | 'neutral' { return value === 'P1' ? 'red' : value === 'P2' ? 'amber' : value === 'P3' ? 'blue' : 'neutral' }
export function healthTone(value: string): 'red' | 'amber' | 'green' | 'neutral' { return ['unhealthy', 'unavailable'].includes(value) ? 'red' : value === 'degraded' ? 'amber' : value === 'healthy' ? 'green' : 'neutral' }
