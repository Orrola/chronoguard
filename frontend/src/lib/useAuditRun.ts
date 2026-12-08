import { useEffect, useRef, useState } from 'react'
import { ApiError, subscribeAudit, workspaceClient } from '../api/client'
import type { AuditProgress, AuditRequest, AuditRun, ConversationRequest, InvestigationReport } from '../api/contracts'

const manualKey = 'chronoguard.active-run'
const active = (run: AuditRun | null) => !!run && ['accepted', 'running'].includes(run.status)

export function useAuditRun(conversation = false) {
  const storageKey = conversation ? 'chronoguard.conversation-run' : manualKey
  const [runId, setRunId] = useState(() => sessionStorage.getItem(storageKey) ?? '')
  const [run, setRun] = useState<AuditRun | null>(null)
  const [events, setEvents] = useState<AuditProgress[]>([])
  const [report, setReport] = useState<InvestigationReport | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [connection, setConnection] = useState<'connecting' | 'connected' | 'reconnecting' | 'closed'>('connecting')
  const [submitting, setSubmitting] = useState(false)
  const submission = useRef(false)
  const lastRequest = useRef<{ payload: string; key: string } | null>(null)

  useEffect(() => {
    if (!runId) return
    const controller = new AbortController()
    let cursor = 0
    let terminal = false
    let statusRequest = false
    async function refresh() {
      if (terminal || statusRequest) return
      statusRequest = true
      try {
        const result = await workspaceClient.run(runId, controller.signal)
        if (controller.signal.aborted) return
        setRun(result)
        setError(null)
        if (!active(result)) {
          const retrieved = result.report_available ? await workspaceClient.report(runId, controller.signal) : null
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
          close()
          setConnection('closed')
          sessionStorage.removeItem(storageKey)
          setRunId('')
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
  }, [runId, storageKey])

  async function submit(body: AuditRequest | ConversationRequest) {
    if (submission.current || active(run) || (runId && !run)) return
    submission.current = true
    setSubmitting(true)
    setError(null)
    const payload = JSON.stringify(body)
    const previous = lastRequest.current
    const key = previous?.payload === payload ? previous.key : crypto.randomUUID()
    lastRequest.current = { payload, key }
    try {
      await workspaceClient.session()
      const accepted = await ('message' in body ? workspaceClient.converse(body, key) : workspaceClient.start(body, key))
      if (accepted.run_id !== runId) {
        setReport(null)
        setEvents([])
        setConnection('connecting')
      }
      setRun(accepted)
      sessionStorage.setItem(storageKey, accepted.run_id)
      setRunId(accepted.run_id)
      lastRequest.current = null
      return accepted
    } catch (failure) {
      setError(failure instanceof ApiError ? failure : new ApiError(0, 'submission_failed', 'Could not submit the investigation.'))
    } finally {
      submission.current = false
      setSubmitting(false)
    }
  }

  function clear() {
    if (submission.current || active(run)) return
    sessionStorage.removeItem(storageKey)
    lastRequest.current = null
    setRunId('')
    setRun(null)
    setEvents([])
    setReport(null)
    setError(null)
    setConnection('closed')
  }

  return { clear, run, events, report, connection, error, submit, busy: submitting || active(run) || Boolean(runId && !run) }
}
