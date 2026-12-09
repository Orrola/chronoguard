import { useEffect, useState } from 'react'
import { ApiError, subscribeAudit, workspaceClient } from '../api/client'
import type { AuditProgress, AuditRequest, AuditRun, ConversationRequest, InvestigationReport } from '../api/contracts'
import type { AuditMode } from './auditDraft'
import { running } from './useInvestigations'
import type { InvestigationKind, useInvestigations } from './useInvestigations'

export function useAuditRun(history: ReturnType<typeof useInvestigations>, kind: InvestigationKind, mode?: AuditMode) {
  const { selected, observe } = history
  const entry = history.current?.kind === kind ? history.current : undefined
  const runId = entry?.runId
  const [run, setRun] = useState<AuditRun | null>(null)
  const [events, setEvents] = useState<AuditProgress[]>([])
  const [report, setReport] = useState<InvestigationReport | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [connection, setConnection] = useState<'connecting' | 'connected' | 'reconnecting' | 'closed'>('connecting')
  const inaccessible = entry?.status === 'expired' || entry?.status === 'session_lost' ? entry.status : null

  useEffect(() => {
    if (!runId || inaccessible) return
    const id = runId
    const controller = new AbortController()
    let cursor = 0
    let terminal = false
    let statusRequest = false
    async function refresh() {
      if (terminal || statusRequest) return
      statusRequest = true
      try {
        const result = await workspaceClient.run(id, controller.signal)
        if (controller.signal.aborted) return
        setRun(result)
        observe(selected, id, result)
        setError(null)
        if (!running(result.status)) {
          const retrieved = result.report_available ? await workspaceClient.report(id, controller.signal) : null
          if (controller.signal.aborted) return
          setReport(retrieved)
          terminal = true
          if (result.error) setError(new ApiError(500, 'run_failed', result.error))
          // Leave the stream open until its terminal event is received.
        }
      } catch (failure) {
        if (controller.signal.aborted) return
        const detail = failure instanceof ApiError ? failure : new ApiError(0, 'connection_failed', 'Could not retrieve the investigation.')
        setError(detail)
        if (detail.status === 404 || detail.status === 401) {
          terminal = true
          observe(selected, id, detail.status === 404 ? 'expired' : 'session_lost')
          close()
          setConnection('closed')
        } else if (detail.status === 409) {
          terminal = true
          setConnection('closed')
          close()
        }
      } finally {
        statusRequest = false
      }
    }
    const close = subscribeAudit(runId, 0, (sequence, event) => {
      if (sequence <= cursor) return
      cursor = sequence
      setEvents(previous => [...previous.slice(-255), { ...event, sequence }])
      if (event.event === 'report_available' || event.event === 'run_failed') {
        close()
        setConnection('closed')
        void refresh()
      }
    }, setConnection)
    void refresh()
    const timer = setInterval(() => { void refresh() }, 2500)
    return () => { controller.abort(); close(); clearInterval(timer) }
  }, [runId, selected, inaccessible, observe])

  async function submit(body: AuditRequest | ConversationRequest) {
    if (inaccessible || running(entry?.status) || (runId && !run)) return
    const pending = history.beginSubmission(selected, kind, body)
    if (!pending) return
    setError(null)
    try {
      await workspaceClient.session()
      const accepted = await ('message' in body ? workspaceClient.converse(body, pending) : workspaceClient.start(body, pending))
      setRun(accepted)
      setReport(null)
      setEvents([])
      setConnection('connecting')
      const investigationId = history.accept(selected, accepted, body, kind, mode)
      history.endSubmission(true)
      return { ...accepted, investigationId }
    } catch (failure) {
      const detail = failure instanceof ApiError ? failure : new ApiError(0, 'submission_failed', 'Could not submit the investigation.')
      setError(detail)
      history.endSubmission(false)
    }
  }

  const visibleRun = run?.run_id === runId ? run : null
  return { run: visibleRun, events, report: visibleRun ? report : null, connection, error, submit, inaccessible,
    reportUnavailable: visibleRun && ['completed', 'partial', 'clarification_required'].includes(visibleRun.status) &&
      (!visibleRun.report_available || error?.status === 409),
    busy: history.sending || !inaccessible && (running(entry?.status) || Boolean(runId && !visibleRun) ||
      Boolean(visibleRun?.report_available && !report && error?.status !== 409)) }
}
