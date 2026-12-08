import { AlertCircle, ArrowUpRight, FileSearch, Info, LoaderCircle } from 'lucide-react'
import { Link } from 'react-router'
import { useId, useRef } from 'react'
import type { ComponentProps, KeyboardEvent, ReactNode } from 'react'

export function Button({ variant = 'primary', className = '', type = 'button', ...props }: ComponentProps<'button'> & {
  variant?: 'primary' | 'secondary'
}) {
  return <button type={type} className={`button button--${variant} ${className}`} {...props} />
}

export function ActionLink({ to, children, variant = 'primary' }: {
  to: string; children: ReactNode; variant?: 'primary' | 'secondary'
}) {
  return <Link to={to} className={`button button--${variant}`}>{children}<ArrowUpRight size={15} aria-hidden /></Link>
}

export function PageHeader({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return <header className="page-heading">
    <div><h1>{title}</h1><p>{children}</p></div>
    {action}
  </header>
}

export function SectionHeader({ title, description, action }: { title: string; description?: string; action?: ReactNode }) {
  return <div className="section-heading">
    <div><h2>{title}</h2>{description && <p>{description}</p>}</div>
    {action}
  </div>
}

const statuses = {
  verified: ['Verified', 'verified'],
  CONFIRMED_LEAKAGE: ['Confirmed leakage', 'risk'],
  POTENTIAL_RISK: ['Potential risk', 'warning'],
  NO_LEAKAGE_DETECTED: ['No leakage detected within scope', 'neutral'],
  INSUFFICIENT_EVIDENCE: ['Insufficient evidence', 'warning'],
  not_assessed: ['Not assessed', 'neutral'],
  configuration_only: ['Configuration only', 'neutral'],
  computed: ['Computed', 'blue'],
  running: ['Running', 'blue'],
  completed: ['Completed', 'blue'],
  failed: ['Failed', 'risk'],
  skipped: ['Skipped', 'neutral'],
  unavailable: ['Unavailable', 'neutral'],
  api_connected: ['API connected', 'blue'],
  integration_pending: ['Integration pending', 'neutral'],
  observed_improvement: ['Observed improvement', 'verified'],
  observed_deterioration: ['Observed deterioration', 'risk'],
} as const

export function Status({ value }: { value: keyof typeof statuses }) {
  const [label, tone] = statuses[value]
  return <span className={`status status--${tone}`}><i aria-hidden />{label}</span>
}

export function Notice({ children, tone = 'info' }: { children: ReactNode; tone?: 'info' | 'warning' }) {
  const Icon = tone === 'warning' ? AlertCircle : Info
  return <div className={`notice notice--${tone}`}><Icon size={17} aria-hidden /><div>{children}</div></div>
}

export function EmptyState({ title, children, state = 'empty' }: {
  title: string; children: ReactNode; state?: 'empty' | 'error' | 'loading'
}) {
  const Icon = state === 'error' ? AlertCircle : state === 'loading' ? LoaderCircle : FileSearch
  return <div className={`empty-state ${state === 'error' ? 'empty-state--error' : ''}`} role={state === 'loading' ? 'status' : undefined}>
    <span className="icon-tile"><Icon size={20} aria-hidden /></span><strong>{title}</strong><p>{children}</p>
  </div>
}

export function Field({ label, help, children }: { label: string; help?: string; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}{help && <small>{help}</small>}</label>
}

export function TextInput(props: ComponentProps<'input'>) {
  return <input {...props} className={`input ${props.className ?? ''}`} />
}

export function Select(props: ComponentProps<'select'>) {
  return <select {...props} className={`input ${props.className ?? ''}`} />
}

export function DataTable({ children, label }: { children: ReactNode; label: string }) {
  return <div className="table-scroll" role="region" aria-label={label} tabIndex={0}><table aria-label={label}>{children}</table></div>
}

export function Tooltip({ label }: { label: string }) {
  const id = useId()
  return <span className="tooltip-wrap">
    <button className="icon-button tooltip-trigger" type="button" aria-label="More information" aria-describedby={id}><Info size={15} aria-hidden /></button>
    <span className="tooltip-box" role="tooltip" id={id}>{label}</span>
  </span>
}

export function EvidenceReference({ path }: { path: string }) {
  return <span className="evidence-reference"><FileSearch size={15} aria-hidden /><code>{path}</code></span>
}

export function Tabs({ label, options, value, onChange, children }: {
  label: string; options: readonly { id: string; label: string }[]; value: string
  onChange: (id: string) => void; children: ReactNode
}) {
  const id = useId()
  const buttons = useRef<(HTMLButtonElement | null)[]>([])
  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    let next: number
    if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = options.length - 1
    else if (event.key === 'ArrowRight') next = (index + 1) % options.length
    else if (event.key === 'ArrowLeft') next = (index + options.length - 1) % options.length
    else return
    event.preventDefault()
    onChange(options[next].id)
    buttons.current[next]?.focus()
    buttons.current[next]?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
  return <>
    <div className="tabs" role="tablist" aria-label={label}>
      {options.map(({ id: key, label: name }, index) =>
        <button type="button" key={key} id={`${id}-${key}`} role="tab" aria-selected={key === value}
          aria-controls={`${id}-panel`} tabIndex={key === value ? 0 : -1}
          ref={node => { buttons.current[index] = node }}
          onClick={() => onChange(key)} onKeyDown={event => onKeyDown(event, index)}>{name}</button>
      )}
    </div>
    <div className="tab-panel" role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${value}`} tabIndex={0}>{children}</div>
  </>
}
