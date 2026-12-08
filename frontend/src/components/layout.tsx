import { BookOpen, ChevronRight, Database, FlaskConical, LayoutDashboard, Menu, ShieldCheck, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation } from 'react-router'
import { initialDraft } from '../lib/auditDraft'

export const routes = [
  { to: '/', label: 'Overview', icon: LayoutDashboard, group: 'Workspace' },
  { to: '/audit', label: 'Model Risk Audit', icon: ShieldCheck, group: 'Workspace' },
  { to: '/data', label: 'Data Explorer', icon: Database, group: 'Workspace' },
  { to: '/experiments', label: 'Experiment Lab', icon: FlaskConical, group: 'Workspace' },
  { to: '/methodology', label: 'Methodology', icon: BookOpen, group: 'Resources' },
] as const

function Sidebar({ onNavigate, close }: { onNavigate?: () => void; close?: () => void }) {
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
            <NavLink key={to} end to={to} onClick={onNavigate}><Icon size={18} strokeWidth={1.8} aria-hidden />{label}</NavLink>
          )}
        </div>
      )}
    </nav>
    <div className="edition"><span className="edition-mark" aria-hidden>CG</span><span>General Edition<small>Temporal intelligence</small></span></div>
  </aside>
}

export function AppLayout() {
  const { pathname } = useLocation()
  const draft = useState(initialDraft)
  const active = routes.find(route => route.to === pathname)
  const page = active?.label ?? 'Page not found'
  const dialog = useRef<HTMLDialogElement>(null)
  const menu = useRef<HTMLButtonElement>(null)
  const content = useRef<HTMLElement>(null)
  const previous = useRef(pathname)
  const close = () => dialog.current?.close()
  useEffect(() => {
    document.title = page + ' · ChronoGuard'
    if (previous.current !== pathname) {
      window.scrollTo(0, 0)
      content.current?.focus({ preventScroll: true })
      previous.current = pathname
    }
  }, [page, pathname])

  return <div className="application">
    <a href="#main-content" className="skip-link">Skip to content</a>
    <div className="desktop-sidebar"><Sidebar /></div>
    <dialog ref={dialog} aria-label="Navigation menu" className="mobile-menu"
      onClose={() => menu.current?.focus()} onClick={event => { if (event.target === event.currentTarget) close() }}>
      <Sidebar close={close} onNavigate={close} />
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
      <main ref={content} id="main-content" className="page-content" tabIndex={-1}><Outlet context={draft} /></main>
    </div>
  </div>
}
