import { useCallback, useEffect, useRef, useState } from 'react'
import type { SetStateAction } from 'react'
import { ApiError, workspaceClient } from '../api/client'
import type { AuditRequest, AuditRun, ConversationRequest, RunStatus } from '../api/contracts'
import { initialDraft } from './auditDraft'
import type { AuditDraft, AuditMode } from './auditDraft'

export type ConversationDraft = { message: string; answerDate?: string; entries: { role: 'researcher' | 'chronoguard'; text: string }[] }
export type InvestigationKind = 'conversation' | 'manual'
type HistoryStatus = RunStatus | 'draft' | 'expired' | 'session_lost'

export interface Investigation {
  id: string
  kind: InvestigationKind
  mode?: AuditMode
  runId?: string
  title: string
  createdAt: string
  status: HistoryStatus
  reportAvailable: boolean
}

const storageKey = 'chronoguard.recent-investigations'
const legacy = { conversation: 'chronoguard.conversation-run', manual: 'chronoguard.active-run' }
const limit = 24
const emptyConversation: ConversationDraft = { message: '', entries: [] }
const runIdPattern = /^[a-f0-9]{32}$/
const validStatuses = ['draft', 'accepted', 'running', 'clarification_required', 'completed', 'partial', 'failed', 'expired', 'session_lost']
const seriesTitles = { A191RL1Q225SBEA: 'Real GDP growth', CPIAUCSL: 'Consumer price index', UNRATE: 'Unemployment rate',
  FEDFUNDS: 'Federal funds rate', GS10: 'Treasury yield' }
const statusLabels: Record<HistoryStatus, string> = { draft: 'Draft', accepted: 'Running', running: 'Running',
  clarification_required: 'Awaiting clarification', completed: 'Completed', partial: 'Partial report', failed: 'Failed',
  expired: 'Expired', session_lost: 'Session ended' }

export const historyStatus = (entry: Investigation) => statusLabels[entry.status]
export const running = (status?: HistoryStatus) => status === 'accepted' || status === 'running'
export const resumable = (entry?: Investigation) => running(entry?.status) || entry?.status === 'clarification_required' || entry?.status === 'failed'

export function investigationTitle(message = '', indicators: readonly (string | undefined)[] = [], model = '') {
  const text = message.toUpperCase()
  const names = Object.entries(seriesTitles).filter(([id, title]) =>
    indicators.includes(id) || new RegExp('\\b' + id + '\\b').test(text) || text.includes(title.toUpperCase()))
    .map(([, title]) => title)
  if (names.length) return names.slice(0, 2).join(' & ') + (names.length > 2 ? ' +' + (names.length - 2) : '')
  if (/\bGDP\b/.test(text)) return 'Real GDP growth'
  if (/\b(?:CPI|INFLATION)\b/.test(text)) return 'Consumer price index'
  if (/\bMODEL D\b|\bREMEDIATION\b/.test(text)) return 'Remediation investigation'
  if (/\bXGBOOST\b/.test(text) || /xgboost/i.test(model)) return 'XGBoost evaluation'
  if (/\bRANDOM FOREST\b/.test(text) || /random[_ -]forest/i.test(model)) return 'Random forest evaluation'
  if (model || /\b(?:MODEL|RMSE|MAE|PREDICTIONS?)\b/.test(text)) return 'Model evaluation'
  if (/\b(?:REVISION|VINTAGE)S?\b/.test(text)) return 'Economic data revisions'
  if (indicators.length || /\b(?:AVAILABLE|AVAILABILITY|CUTOFF)\b/.test(text)) return 'Historical availability'
  return 'Research investigation'
}

export function investigationPath(entry: Investigation) {
  return entry.kind === 'manual' ? '/audit?mode=' + (entry.mode ?? 'full') + '&stage=review' : '/audit'
}

function unavailable(error: unknown) {
  if (!(error instanceof ApiError)) return null
  if (error.status === 401) return 'session_lost' as const
  if (error.status === 404) return 'expired' as const
  return null
}

function readHistory(): Investigation[] {
  try {
    const stored: unknown = JSON.parse(sessionStorage.getItem(storageKey) ?? '[]')
    const rows: Investigation[] = Array.isArray(stored) ? stored.filter(item =>
      item && typeof item.id === 'string' && (item.kind === 'conversation' || item.kind === 'manual') &&
      typeof item.title === 'string' && item.title.length <= 75 && Number.isFinite(Date.parse(item.createdAt)) &&
      validStatuses.includes(item.status) && (item.runId === undefined || runIdPattern.test(item.runId)) &&
      typeof item.reportAvailable === 'boolean').slice(0, limit) : []
    for (const kind of ['manual', 'conversation'] as const) {
      const runId = sessionStorage.getItem(legacy[kind])
      if (runId && runIdPattern.test(runId)) {
        const existing = rows.findIndex(entry => entry.runId === runId)
        if (existing >= 0) rows.splice(existing, 1)
        rows.unshift({ id: runId, runId, kind, title: 'Research investigation', createdAt: new Date().toISOString(),
          status: 'accepted', reportAvailable: false })
      }
    }
    return rows.slice(0, limit)
  } catch {
    return []
  }
}

type Drafts = { conversation?: ConversationDraft; manual?: AuditDraft }

export function useInvestigations(auditOpen: boolean) {
  const [records, setRecords] = useState(readHistory)
  const [selected, setSelected] = useState(() => resumable(records[0]) ? records[0].id : crypto.randomUUID())
  const [drafts, setDrafts] = useState<Record<string, Drafts>>({})
  const selection = useRef(selected)
  const [sending, setSending] = useState(false)
  const pending = useRef<string | null>(null)
  const requests = useRef(new Map<string, { payload: string; key: string }>())

  function beginSubmission(id: string, kind: InvestigationKind, body: AuditRequest | ConversationRequest) {
    if (pending.current) return
    const slot = id + ':' + kind
    const payload = JSON.stringify(body)
    const previous = requests.current.get(slot)
    const key = previous?.payload === payload ? previous.key : crypto.randomUUID()
    requests.current.set(slot, { payload, key })
    pending.current = slot
    setSending(true)
    return key
  }

  function endSubmission(accepted: boolean) {
    if (accepted && pending.current) requests.current.delete(pending.current)
    pending.current = null
    setSending(false)
  }
  const current = records.find(entry => entry.id === selected)

  useEffect(() => {
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(records.filter(row => row.status !== 'draft')))
      for (const key of Object.values(legacy)) sessionStorage.removeItem(key)
    } catch { /* The current tab can still use its in-memory history. */ }
  }, [records])

  function select(id: string) {
    selection.current = id
    setSelected(id)
  }

  function startNew(message = '') {
    const id = crypto.randomUUID()
    select(id)
    if (message) rememberConversation(id, { message, entries: [] })
  }

  const updateRecord = useCallback((id: string, change: (before?: Investigation) => Investigation | undefined) => {
    setRecords(rows => {
      const previous = rows.find(entry => entry.id === id)
      const next = change(previous)
      if (!next || next === previous) return rows
      if (previous) return rows.map(entry => entry.id === id ? next : entry)
      if (rows.length < limit) return [next, ...rows]
      const oldest = [...rows].reverse().filter(entry => entry.id !== selection.current)
      const oldestRemovable = oldest.find(entry => ['draft', 'expired', 'session_lost'].includes(entry.status))
        ?? (next.status === 'draft' ? undefined : oldest.find(entry => !resumable(entry)))
      if (!oldestRemovable && next.status === 'draft') return rows
      return [next, ...rows.filter(entry => entry !== oldestRemovable)].slice(0, limit)
    })
  }, [])

  const rememberDraft = useCallback((id: string, kind: InvestigationKind, title: string) => {
    const createdAt = new Date().toISOString()
    updateRecord(id, previous => previous?.runId ? previous : {
      id, title, kind, createdAt: previous?.createdAt ?? createdAt, status: 'draft', reportAvailable: false,
    })
  }, [updateRecord])

  function rememberConversation(id: string, draft: ConversationDraft) {
    setDrafts(rows => ({ ...rows, [id]: { ...rows[id], conversation: draft } }))
    if ((draft.message || draft.entries[0]?.text)?.trim()) {
      rememberDraft(id, 'conversation', investigationTitle(draft.entries[0]?.text || draft.message))
    }
  }

  function changeManual(action: SetStateAction<AuditDraft>) {
    setDrafts(rows => {
      const before = rows[selected]?.manual ?? initialDraft
      const manual = typeof action === 'function' ? action(before) : action
      return { ...rows, [selected]: { ...rows[selected], manual } }
    })
  }

  const manual = drafts[selected]?.manual ?? initialDraft
  useEffect(() => {
    if (manual === initialDraft || current?.runId || current?.kind === 'conversation') return
    rememberDraft(selected, 'manual', investigationTitle('', manual.features.map(row => row.indicator.id), manual.model.model_type))
  }, [manual, selected, current?.runId, current?.kind, rememberDraft])

  useEffect(() => {
    const retained = new Set([selected, ...records.map(entry => entry.id)])
    let active = true
    queueMicrotask(() => {
      if (!active) return
      setDrafts(rows => {
        const keys = Object.keys(rows)
        return keys.every(id => retained.has(id)) ? rows : Object.fromEntries(keys.filter(id => retained.has(id)).map(id => [id, rows[id]]))
      })
      for (const slot of requests.current.keys()) if (!retained.has(slot.split(':')[0]) && slot !== pending.current) requests.current.delete(slot)
    })
    return () => { active = false }
  }, [records, selected])

  function accept(id: string, run: AuditRun, body: AuditRequest | ConversationRequest, kind: InvestigationKind, mode?: AuditMode) {
    const previous = records.find(entry => entry.id === id)
    const fork = !!previous?.runId && (previous.kind !== kind ||
      kind === 'manual' && ['completed', 'partial'].includes(previous.status))
    const target = fork ? crypto.randomUUID() : id
    const title = 'message' in body ? investigationTitle(body.message)
      : investigationTitle('', body.features.map(row => row.series_id), body.model_specification?.model_type)
    updateRecord(target, old => ({ id: target, kind, mode, title: old?.runId ? old.title : title,
      createdAt: old?.createdAt ?? run.accepted_at, runId: run.run_id, status: run.status, reportAvailable: run.report_available }))
    if (fork) {
      setDrafts(rows => ({ ...rows, [target]: rows[id] ?? {} }))
      if (selection.current === id) select(target)
    }
    return target
  }

  const observe = useCallback((id: string, runId: string, result: AuditRun | 'expired' | 'session_lost') => {
    updateRecord(id, row => {
      if (!row || row.runId !== runId) return row
      const status = typeof result === 'string' ? result : result.status
      const reportAvailable = typeof result !== 'string' && result.report_available
      return row.status === status && row.reportAvailable === reportAvailable ? row : { ...row, status, reportAvailable }
    })
  }, [updateRecord])

  const activeInBackground = records.filter(row => (!auditOpen || row.id !== selected) && row.runId && running(row.status)).map(row => row.id + ':' + row.runId).join(',')
  useEffect(() => {
    if (!activeInBackground) return
    const controller = new AbortController()
    let busy = false
    async function refresh() {
      if (busy) return
      busy = true
      await Promise.all(activeInBackground.split(',').map(async item => {
        const [id, runId] = item.split(':')
        try {
          const result = await workspaceClient.run(runId, controller.signal)
          if (!controller.signal.aborted) observe(id, runId, result)
        } catch (error) {
          const status = unavailable(error)
          if (status && !controller.signal.aborted) observe(id, runId, status)
        }
      }))
      busy = false
    }
    void refresh()
    const timer = setInterval(() => { void refresh() }, 5000)
    return () => { controller.abort(); clearInterval(timer) }
  }, [activeInBackground, observe])

  return { records, current, selected, select, startNew, accept, observe, sending, beginSubmission, endSubmission,
    conversation: drafts[selected]?.conversation ?? emptyConversation, rememberConversation, manual, changeManual }
}
