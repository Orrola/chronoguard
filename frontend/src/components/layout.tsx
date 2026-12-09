import { BookOpen, ChevronRight, Database, FlaskConical, LayoutDashboard, Menu, Plus, ShieldCheck, X } from 'lucide-react'
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router'
import { historyStatus, investigationPath, resumable, running, useInvestigations } from '../lib/useInvestigations'
import type { Investigation } from '../lib/useInvestigations'
import { Button } from './ui'

export const routes = [
  { to: '/', label: 'Overview', icon: LayoutDashboard, group: 'Workspace' },
  { to: '/audit', label: 'Model Risk Audit', icon: ShieldCheck, group: 'Workspace' },
  { to: '/data', label: 'Data Explorer', icon: Database, group: 'Workspace' },
  { to: '/experiments', label: 'Experiment Lab', icon: FlaskConical, group: 'Workspace' },
  { to: '/methodology', label: 'Methodology', icon: BookOpen, group: 'Resources' },
] as const

function Sidebar({ investigations, open, toggle, newInvestigation, enter, onNavigate, close }: {
  investigations: ReturnType<typeof useInvestigations>; open: boolean; toggle: () => void
  newInvestigation: () => void; enter: () => void; onNavigate?: () => void; close?: () => void
}) {
  const secondaryId = useId()
  const [recent, setRecent] = useState(true)
  const location = useLocation()
  const current = investigations.current
  const auditPath = current && resumable(current) ? investigationPath(current) : '/audit'
  const time = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
  function navigateInvestigation(event: React.MouseEvent<HTMLAnchorElement>) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    enter()
    onNavigate?.()
  }
  function recentLink(entry: Investigation) {
    return <Link to={investigationPath(entry)} state={{ investigation: entry.id }} onClick={onNavigate}
      aria-current={location.pathname === '/audit' && entry.id === investigations.selected ? 'true' : undefined}>
      <span className="investigation-link-title">{entry.title}</span>
      <span className="investigation-link-meta"><span>{historyStatus(entry)}</span><time dateTime={entry.createdAt}>{time.format(new Date(entry.createdAt))}</time></span>
    </Link>
  }
  return <aside className="sidebar">
    <div className="brand-row">
      <Link to="/" className="brand" onClick={onNavigate}>
        <img src="/chronoguard.svg" width="38" height="38" alt="" />
        <span>ChronoGuard<small>Research workspace</small></span>
      </Link>
      {close && <button type="button" className="icon-button sidebar-close" aria-label="Close navigation" onClick={close}><X size={20} /></button>}
    </div>
    <nav aria-label="Primary navigation" className="sidebar-nav">
      {(['Workspace', 'Resources'] as const).map(group =>
        <div key={group} className="nav-group">
          <div className="nav-label">{group}</div>
          {routes.filter(route => route.group === group).map(({ to, label, icon: Icon }) =>
            to !== '/audit' ? <NavLink key={to} end to={to} onClick={onNavigate}><Icon size={18} strokeWidth={1.8} aria-hidden />{label}</NavLink>
              : <div key={to}>
                <div className="audit-nav-row">
                  <NavLink end to={auditPath} onClick={navigateInvestigation}><Icon size={18} strokeWidth={1.8} aria-hidden />{label}</NavLink>
                  <button type="button" className="audit-nav-toggle" aria-label="Investigation navigation"
                    aria-expanded={open} aria-controls={secondaryId} onClick={toggle}><ChevronRight size={16} aria-hidden /></button>
                </div>
                <div id={secondaryId} className="investigation-navigation" hidden={!open}>
                  <button type="button" className="investigation-nav-action" onClick={() => { onNavigate?.(); newInvestigation() }}>
                    <Plus size={15} aria-hidden />New Investigation
                  </button>
                  <button type="button" className="investigation-nav-action investigation-recent-toggle" aria-expanded={recent}
                    aria-controls={secondaryId + '-recent'} onClick={() => setRecent(value => !value)}>
                    <ChevronRight size={14} aria-hidden />Recent Investigations
                  </button>
                  <div id={secondaryId + '-recent'} hidden={!recent}>
                    {investigations.records.length ? <ul className="investigation-list">{investigations.records.map(entry =>
                      <li key={entry.id}>{recentLink(entry)}</li>)}</ul>
                      : <p className="investigation-nav-note">No investigations in this tab.</p>}
                  </div>
                </div>
              </div>
          )}
        </div>
      )}
    </nav>
    <div className="edition"><span className="edition-mark" aria-hidden>CG</span><span>General Edition<small>Temporal intelligence</small></span></div>
  </aside>
}

export function AppLayout() {
  const location = useLocation()
  const { pathname } = location
  const navigate = useNavigate()
  const investigations = useInvestigations(pathname === '/audit')
  const { current, select, startNew, sending } = investigations
  const [open, setOpen] = useState(true)
  const [confirmAt, setConfirmAt] = useState('')
  const confirmNew = confirmAt === location.key
  const returnTo = useRef(pathname)

  function enter() {
    setConfirmAt('')
    if (!sending && current && !resumable(current) && current.status !== 'draft') startNew()
  }

  useLayoutEffect(() => {
    const comingBack = returnTo.current !== pathname
    returnTo.current = pathname
    if (pathname !== '/audit') return
    const requested = (location.state as { investigation?: string } | null)?.investigation
    if (requested && investigations.records.some(entry => entry.id === requested)) {
      select(requested)
    } else if (comingBack && !location.search) {
      enter()
    }
    // Selection is applied on navigation, not when a run changes status.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.key, pathname])

  function create(message = '') {
    setConfirmAt('')
    startNew(message)
    navigate('/audit', { state: { newInvestigation: true } })
  }

  function newInvestigation() {
    if (running(current?.status) || current?.status === 'clarification_required' || sending) {
      setConfirmAt(location.key)
    } else {
      create()
    }
  }
  const sidebar = { investigations, open, toggle: () => setOpen(value => !value), newInvestigation, enter }
  const active = routes.find(route => route.to === pathname)
  const page = active?.label ?? 'Page not found'
  const dialog = useRef<HTMLDialogElement>(null)
  const menu = useRef<HTMLButtonElement>(null)
  const content = useRef<HTMLElement>(null)
  const previous = useRef(pathname)
  const close = () => dialog.current?.close()
  useEffect(() => {
    document.title = page + ' · ChronoGuard'
    if (previous.current !== pathname || location.state?.investigation || location.state?.newInvestigation) {
      window.scrollTo(0, 0)
      content.current?.focus({ preventScroll: true })
      previous.current = pathname
    }
  }, [page, pathname, location.key, location.state])

  return <div className="application">
    <a href="#main-content" className="skip-link">Skip to content</a>
    <div className="desktop-sidebar"><Sidebar {...sidebar} /></div>
    <dialog ref={dialog} aria-label="Navigation menu" className="mobile-menu"
      onClose={() => menu.current?.focus()} onClick={event => { if (event.target === event.currentTarget) close() }}>
      <Sidebar {...sidebar} close={close} onNavigate={close} />
    </dialog>
    <div className="workspace">
      <header className="topbar">
        <div className="topbar-context">
          <button type="button" ref={menu} className="icon-button mobile-toggle" aria-label="Open navigation"
            aria-haspopup="dialog" onClick={() => dialog.current?.showModal()}><Menu size={22} /></button>
          <nav aria-label="Breadcrumb" className="breadcrumb">
            <span>{active?.group ?? 'Workspace'}</span><ChevronRight size={13} aria-hidden /><span aria-current="page">{page}</span>
          </nav>
        </div>
        <div className="topbar-right"><span className="local-indicator"><i aria-hidden />Local evidence</span><Link to="/methodology" className="topbar-help"><BookOpen size={15} aria-hidden /><span>Methodology</span></Link></div>
      </header>
      <main ref={content} id="main-content" className="page-content" tabIndex={-1}>
        {confirmNew && <section className="panel investigation-switch" aria-label="Start another investigation">
          <h2>Start another investigation?</h2>
          <p>{sending ? 'Wait for the current submission to be accepted before switching.'
            : running(current?.status) ? 'The current investigation will keep running. Reopen it from Recent Investigations to follow its progress.'
              : 'The current investigation will remain in Recent Investigations. You can return to answer its clarification.'}</p>
          <div className="button-row"><Button disabled={sending} onClick={() => create()}>Start new investigation</Button>
            <Button variant="secondary" onClick={() => setConfirmAt('')}>Keep current investigation</Button></div>
        </section>}
        <Outlet context={{ draft: [investigations.manual, investigations.changeManual], investigations, newInvestigation, create }} />
      </main>
    </div>
  </div>
}
