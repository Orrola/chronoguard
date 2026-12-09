import type { AgentRole, AuditProgress, AuditRun, Dimension } from '../api/contracts'

export const agents = {
  lead: { title: 'Lead Agent', specialty: 'Research Coordinator', description: 'Understands the research objective, resolves the investigation scope, coordinates specialist analysis, and reviews the resulting evidence.' },
  availability: { title: 'Agent A', specialty: 'Availability Auditor', description: 'Investigates whether economic observations were available at the historical forecast cutoff and identifies eligible alternatives.' },
  revision: { title: 'Agent B', specialty: 'Revision Auditor', description: 'Examines historical data vintages, revision exposure, and evidence of temporally invalid data usage.' },
  model_impact: { title: 'Agent C', specialty: 'Model Impact & Remediation Analyst', description: 'Evaluates relevant model-performance evidence and develops model-specific recommendations under historically valid information constraints.' },
} satisfies Record<AgentRole, { title: string; specialty: string; description: string }>

type AgentState = 'Pending' | 'Scope pending' | 'Running' | 'Completed' | 'Not requested' | 'Failed' | 'Retrying' | 'Interrupted' | 'Insufficient evidence'
type PhaseState = 'Pending' | 'Running' | 'Completed' | 'Awaiting clarification' | 'Failed' | 'Interrupted' | 'Unknown'
const roles = Object.keys(agents) as AgentRole[]
const terminal = ['completed', 'partial', 'failed', 'clarification_required']
const statusLabels: Record<string, string> = {
  completed: 'Completed', partial: 'Partially completed', partially_completed: 'Partially completed',
  accepted: 'Accepted', running: 'Running', failed: 'Failed', execution_failed: 'Failed',
  clarification_required: 'Awaiting clarification', insufficient_evidence: 'Insufficient evidence',
  budget_exhausted: 'Budget exhausted', deadline_exceeded: 'Deadline exceeded', model_error: 'Provider error',
}
export const executionLabel = (key: string) => statusLabels[key] ?? key.replaceAll('_', ' ')

export function describeEvent(event: AuditProgress) {
  if (event.event === 'tool_started') {
    if (event.tool === 'resolve_research_scope' || event.tool === 'set_scope' || event.tool === 'search_series') {
      return 'Understanding the research request and resolving relevant indicators.'
    }
    if (event.role === 'availability') return 'Verifying what information was available at the historical cutoff.'
    if (event.role === 'revision') return 'Comparing historical data versions for the requested scope.'
    if (event.role === 'model_impact') return /remediat/.test(event.tool ?? '') ? 'Developing corrective actions from verified findings.'
      : 'Reviewing applicable metrics and available model-performance evidence.'
    return 'Starting a recorded Lead action.'
  }
  const messages: Record<string, string> = {
    run_started: 'Investigation started.',
    scope_validated: 'Resolved the investigation scope and checked the required inputs.',
    series_resolved: 'Verified the identity of an economic indicator.',
    historical_query_plan_validated: 'Checked the historical schedule and its query budget.',
    schedule_generated: 'Prepared the requested historical cutoffs.',
    specialists_dispatched: event.parallel_requested ? 'Dispatched availability and revision work in parallel.' : 'Dispatched requested specialist work.',
    specialist_started: 'Specialist investigation started.',
    specialist_finished: 'Specialist returned an execution outcome.',
    specialist_deadline: 'Specialist reached the investigation deadline.',
    lead_review: 'Reviewing specialist evidence for the final conclusions.',
    provider_retry: 'The AI provider returned a transient error. A bounded retry is in progress.',
    evidence_collected: 'Collected evidence from a recorded source.',
    tool_completed: 'A recorded tool returned an outcome.',
    investigation_reused: 'Reused evidence already verified within this investigation.',
    historical_progress: 'Recorded another historical schedule checkpoint.',
    run_finished: 'Investigation execution ended.',
    report_available: event.status === 'clarification_required' ? 'A clarification question is available.' : 'The structured report is available.',
    run_failed: 'The investigation ended without a report.',
  }
  return messages[event.event] ?? 'Recorded an execution event.'
}

export function executionProgress(events: AuditProgress[], run: AuditRun, planned: Dimension[], disconnected: boolean) {
  const scope = events.filter(event => event.event === 'scope_validated').at(-1)?.dimensions
  const requested = new Set<AgentRole>(['lead', ...(scope ?? planned), ...events.flatMap(event =>
    event.event === 'specialists_dispatched' ? event.roles ?? [] : [])])
  const ended = terminal.includes(run.status)
  const clarifying = run.status === 'clarification_required'
  const roster = Object.fromEntries(roles.map(role => [role, {
    state: (requested.has(role) ? 'Pending' : !scope && !planned.length && (!ended || clarifying) ? 'Scope pending' : 'Not requested') as AgentState,
    latest: '', calls: 0, evidence: new Set<string>(), seconds: undefined as number | undefined,
  }])) as Record<AgentRole, { state: AgentState; latest: string; calls: number; evidence: Set<string>; seconds?: number }>
  const timestamps = new Map<string, string>()
  const evidence = new Set<string>()
  for (const event of events) {
    for (const id of event.evidence_ids ?? []) evidence.add(id)
    if (event.event === 'specialists_dispatched') {
      for (const role of event.roles ?? []) roster[role].state = 'Pending'
    }
    if (event.event === 'lead_review') {
      roster.lead.state = 'Running'
      roster.lead.latest = describeEvent(event)
      event.evidence_ids?.forEach(id => roster.lead.evidence.add(id))
    }
    if (event.event === 'run_started') roster.lead.state = 'Running'
    if (!event.role || !roster[event.role]) continue
    const agent = roster[event.role]
    agent.latest = describeEvent(event)
    event.evidence_ids?.forEach(id => agent.evidence.add(id))
    if (event.event === 'specialist_started' || event.event === 'tool_started') agent.state = 'Running'
    if (event.event === 'specialist_started' && event.invocation_id) timestamps.set(event.invocation_id, event.at)
    if (event.event === 'tool_started') agent.calls += 1
    if (event.event === 'provider_retry') agent.state = 'Retrying'
    if (event.event === 'specialist_deadline') agent.state = 'Interrupted'
    if (event.event === 'specialist_finished') {
      agent.state = event.status === 'completed' ? 'Completed' : event.status === 'insufficient_evidence' ? 'Insufficient evidence' : 'Failed'
      if (event.duration_seconds != null) agent.seconds = event.duration_seconds
      else if (event.invocation_id && timestamps.has(event.invocation_id)) {
        const seconds = (Date.parse(event.at) - Date.parse(timestamps.get(event.invocation_id)!)) / 1000
        if (Number.isFinite(seconds) && seconds >= 0) agent.seconds = seconds
      }
    }
  }
  if (ended) roster.lead.state = run.status === 'failed' && !scope ? 'Failed' : 'Completed'
  const saw = (...names: string[]) => events.some(event => names.includes(event.event))
  const scoped = !!scope
  const dispatched = saw('specialists_dispatched', 'specialist_started')
  const review = saw('lead_review')
  const working = roles.slice(1).some(role => ['Running', 'Retrying', 'Pending'].includes(roster[role].state) && requested.has(role))
  const failed = roles.slice(1).some(role => ['Interrupted', 'Failed'].includes(roster[role].state))
  const resolved = events.some(event => event.event === 'tool_completed' && ['resolve_research_scope', 'set_scope'].includes(event.tool ?? '') && event.status === 'completed')
  const uncertain: PhaseState = ended && !clarifying ? 'Unknown' : 'Pending'
  const finalAvailable = !clarifying && (saw('report_available') || run.report_available)
  const phases: [string, PhaseState][] = [
    ['Understand Request', scoped || resolved || clarifying && planned.length > 0 ? 'Completed'
      : saw('run_started') ? ended ? 'Unknown' : disconnected ? 'Interrupted' : 'Running' : uncertain],
    ['Validate Scope', clarifying ? 'Awaiting clarification' : scoped ? 'Completed' : resolved && !ended ? 'Running' : uncertain],
    ['Investigate Risks', dispatched ? working && !ended ? disconnected ? 'Interrupted' : 'Running' : failed ? 'Interrupted' : review ? 'Completed' : 'Unknown' : uncertain],
    ['Review Evidence', review ? ended ? 'Completed' : working ? 'Running' : 'Completed' : uncertain],
    ['Generate Report', finalAvailable ? 'Completed' : saw('run_failed') ? 'Failed' : uncertain],
  ]
  return { roster, evidence, phases, requested, parallel: events.some(event => event.event === 'specialists_dispatched'
    && event.parallel_requested && event.roles?.includes('availability') && event.roles?.includes('revision')),
    review, finalAvailable, completed: roles.slice(1).filter(role => roster[role].state === 'Completed').length }
}
