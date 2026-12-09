import { Download, FileSearch } from 'lucide-react'
import type { ReactNode } from 'react'
import type { InvestigationReport } from '../api/contracts'
import { comparisonCsv, download, featureCsv, metricCsv, reportFilename } from '../lib/exportData'
import { formatDate, formatTimestamp } from '../lib/dates'
import { featureInfo, historicalRows, label, list, object, percent, precise, records, reportMetrics, revealReportTarget, revisionRows, shown, strings, text } from '../lib/reportData'
import type { Row } from '../lib/reportData'
import { executionLabel } from '../lib/executionProgress'
import { Button, DataTable, Notice, Status } from './ui'

const names: Record<string, string> = {
  lead: 'Lead Agent', availability: 'Availability Auditor', revision: 'Revision Auditor', model_impact: 'Model Impact Analyst',
}
const validationLabels: Record<string, string> = {
  verified_data_correction: 'Verified data correction', candidate_model_improvement: 'Candidate model improvement',
  experiment_validated_action: 'Experimentally evaluated action', insufficient_evidence: 'Additional evidence required',
}
const evidenceAnchor = (id: string) => 'evidence-' + encodeURIComponent(id)

function Risk({ status }: { status: unknown }) {
  if (status === 'CONFIRMED_LEAKAGE' || status === 'POTENTIAL_RISK' || status === 'NO_LEAKAGE_DETECTED' || status === 'INSUFFICIENT_EVIDENCE') {
    return <Status value={status} />
  }
  return <span>{label(status)}</span>
}

function EvidenceLinks({ ids, registry }: { ids: unknown; registry: Row }) {
  const known = [...new Set(strings(ids))].filter(id => id in registry)
  if (!known.length) return <>Unavailable</>
  return <span className="evidence-links">{known.map(id => <a key={id} href={`#${evidenceAnchor(id)}`}
    onClick={() => revealReportTarget(evidenceAnchor(id))}>{id}</a>)}</span>
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return <section id={id} className="report-section"><h3>{title}</h3>{children}</section>
}

function KeyValues({ entries }: { entries: [string, ReactNode][] }) {
  return <dl className="report-kv">{entries.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
}

function Bullets({ values }: { values: unknown }) {
  return <ul className="report-bullets">{strings(values).map((line, i) => <li key={i}>{line}</li>)}</ul>
}

function FieldTable({ title, headers, values }: { title: string; headers: string[]; values: ReactNode[][] }) {
  if (!values.length) return <p className="field-note">No rows were available for this scope.</p>
  return <DataTable label={title}><thead><tr>{headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead>
    <tbody>{values.map((row, i) => <tr key={i}>{row.map((value, j) => j === 0 ?
      <th scope="row" key={j}>{value}</th> : <td key={j}>{value}</td>)}</tr>)}</tbody>
  </DataTable>
}

const yesNo = (value: unknown) => typeof value === 'boolean' ? value ? 'Yes' : 'No' : 'Unavailable'
const duration = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value.toFixed(2) : 'Unavailable'
const day = (value: unknown) => formatDate(typeof value === 'string' ? value : null)
const unit = (value: unknown, units: unknown) => shown(value) ? `${precise(value)}${shown(units) ? ' ' + text(units) : ''}` : 'Unavailable'
const pair = (start: unknown, end: unknown) => shown(end) && end !== start ? `${day(start)} to ${day(end)}` : day(start)
function states(source: unknown) {
  const groups = Object.entries(object(source))
  return groups.length ? groups.map(([key, value]) => `${key}: ${label(value)}`).join(' · ') : label(source)
}

function CoverageBars({ summaries }: { summaries: unknown }) {
  return <div className="report-visual-grid">{Object.values(object(summaries)).map(value => {
    const item = object(value), stats = object(item.statistics)
    if (typeof stats.requested !== 'number' || stats.requested <= 0 || typeof stats.assessed !== 'number') return null
    return <figure className="report-visual" key={text(item.series_id)}>
      <figcaption><strong>{text(item.series_id)}</strong> · Historical availability coverage</figcaption>
      <meter aria-label={text(item.series_id) + ' assessed observation coverage'} min={0} max={stats.requested} value={stats.assessed} />
      <p>{stats.assessed} of {stats.requested} observations assessed · {percent(stats.historical_availability_rate)} available among assessed</p>
      <p className="field-note">{[
        ['Not yet available', stats.not_yet_available], ['Explicitly missing', stats.explicit_missing],
        ['Unknown or archive unavailable', stats.unknown_or_archive_unavailable], ['Retrieval failed', stats.execution_failure], ['Unexamined', stats.unexamined],
      ].filter(([, count]) => typeof count === 'number').map(([name, count]) => name + ' ' + count).join(' · ')}</p>
    </figure>
  })}</div>
}

function AvailabilityTimeline({ report, info, publication, alternatives }: {
  report: InvestigationReport; info: Row; publication: Row[]; alternatives: Row[]
}) {
  if (!report.forecast_cutoff) return null
  const steps = [
    { name: 'Requested observation', date: info.observation_start },
    { name: 'Forecast cutoff', date: report.forecast_cutoff },
    ...publication.filter(row => row.first_recorded_release && text(row.evidence_id) in report.evidence_registry)
      .map(row => ({ name: 'First recorded release', date: row.first_recorded_release, evidence: row.evidence_id })),
    ...alternatives.filter(row => text(row.evidence_id) in report.evidence_registry).map(row => ({
      name: 'Eligible alternative', date: row.recommended_observation_date ?? list(row.observation_dates)[0], evidence: row.evidence_id,
    })),
  ].filter(step => day(step.date) !== 'Unavailable').sort((one, two) => day(one.date).localeCompare(day(two.date)))
  if (steps.length < 3) return null
  return <figure className="report-visual"><figcaption><strong>Historical information timeline</strong> · Date order</figcaption>
    <ol className="historical-timeline">{steps.map((step, index) => <li key={index}>
      <span>{step.name}</span><time dateTime={day(step.date)}>{day(step.date)}</time>
      {'evidence' in step && <EvidenceLinks ids={[step.evidence]} registry={report.evidence_registry} />}
    </li>)}</ol>
  </figure>
}

function RevisionChart({ rows, units }: { rows: Row[]; units: unknown }) {
  const matched = rows.filter(row => shown(row.signed_difference) && Number.isFinite(Number(row.signed_difference)))
  if (matched.length < 2) return null
  const max = Math.max(...matched.map(row => Math.abs(Number(row.signed_difference))))
  if (!max) return null
  return <figure className="report-visual">
    <figcaption><strong>Signed revisions</strong> · {matched.length} matched observations · {text(units, 'Series units')}</figcaption>
    <p>{matched.filter(row => Number(row.signed_difference) > 0).length} upward · {matched.filter(row => Number(row.signed_difference) < 0).length} downward</p>
    <ul className="revision-chart">{matched.slice(0, 20).map((row, index) => <li key={index}>
      <span>{day(row.observation_date)}</span><meter aria-label={'Absolute revision on ' + day(row.observation_date)} min={0}
        max={max} value={Math.abs(Number(row.signed_difference))} /><code>{precise(row.signed_difference)}</code>
    </li>)}</ul>
    {matched.length > 20 && <p className="field-note">First 20 matched observations are shown. The complete sample is in the comparison table.</p>}
  </figure>
}

function TemporalSummary({ report, role }: { report: InvestigationReport; role: 'availability' | 'revision' }) {
  const batches = records(report.historical_results).filter(batch => batch.role === role)
  if (!batches.length) return null
  return <div className="page-stack compact-stack temporal-summary">
    {batches.map((batch, i) => <div key={i}>
      {role === 'availability' && <CoverageBars summaries={batch.summaries} />}
      <FieldTable title={role === 'availability' ? 'Historical availability statistics' : 'Historical revision statistics'}
        headers={role === 'availability'
          ? ['Series', 'Requested', 'Assessed', 'Available', 'Availability rate', 'Evidence coverage', 'Median lag (days)', 'Lag range (days)', 'P95 lag (days)', 'Missing', 'Unknown or archive unavailable', 'Unexamined']
          : ['Series', 'Requested', 'Matched', 'Comparison coverage', 'Archive coverage', 'Changed', 'Mean absolute revision', 'Maximum absolute revision', 'Unexamined']}
        values={Object.values(object(batch.summaries)).map(value => {
          const item = object(value)
          const stats = object(item.statistics)
          return role === 'availability' ? [text(item.series_id), text(stats.requested), text(stats.assessed), text(stats.available),
            percent(stats.historical_availability_rate), percent(stats.evidence_coverage_rate), precise(stats.lag_median_days),
            shown(stats.lag_min_days) && shown(stats.lag_max_days) ? `${text(stats.lag_min_days)} to ${text(stats.lag_max_days)}` : 'Unavailable',
            precise(stats.lag_p95_days), text(stats.explicit_missing), text(stats.unknown_or_archive_unavailable), text(stats.unexamined)]
            : [text(item.series_id), text(stats.requested), text(stats.matched), percent(stats.comparison_coverage_rate), percent(stats.archive_coverage_rate),
              text(stats.changed), unit(stats.mean_absolute_difference, stats.magnitude_units), unit(stats.maximum_absolute_difference, stats.magnitude_units), text(stats.unexamined)]
        })} />
      {Object.values(object(batch.summaries)).slice(0, 1).map((summary, index) => {
        const stats = object(object(summary).statistics)
        return <p className="field-note" key={index}>{[stats.lag_definition, stats.limitation].filter(shown).map(value => text(value)).join(' ')}</p>
      })}
    </div>)}
    <FieldTable title={role === 'availability' ? 'Historical publication results by cutoff' : 'Historical revision results by cutoff'}
      headers={role === 'availability' ? ['Series', 'Observation', 'Cutoff', 'Availability', 'Eligibility', 'First recorded release', 'Lag (days)', 'Eligible alternative', 'Risk', 'Evidence']
        : ['Series', 'Observation', 'Cutoff', 'PIT value', 'Comparison vintage', 'Comparison value', 'Signed change', 'Absolute change', 'Actual usage verification', 'Risk', 'Evidence']}
      values={historicalRows(report).filter(item => item.dimension === role).map((item, i) => {
        const alt = object(item.eligible_alternative)
        const common = [text(item.series_id), day(item.observation_date), day(item.forecast_cutoff)]
        const tail = [<Risk key={i} status={item.risk_status} />, <EvidenceLinks key={i} ids={item.evidence_ids} registry={report.evidence_registry} />]
        return role === 'availability'
          ? [...common, label(item.availability), label(item.eligibility), day(item.first_recorded_release), text(item.publication_lag_days),
            Object.keys(alt).length ? `${day(alt.observation_date ?? alt.recommended_observation_date)} · ${unit(alt.value ?? alt.point_in_time_value, item.units)}` : label(item.alternative_status), ...tail]
          : [...common, unit(item.point_in_time_value, item.units),
            shown(item.comparison_vintage) ? day(item.comparison_vintage) : item.comparison_lookup_status === 'verified' ? 'Latest' : 'Unavailable',
            unit(item.comparison_value, item.units), precise(item.signed_difference), precise(item.absolute_difference),
            label(item.reported_revision_provenance), ...tail]
      })} />
  </div>
}

function FeatureResults({ report, role }: { report: InvestigationReport; role: 'availability' | 'revision' }) {
  const registry = report.evidence_registry
  return <div className="page-stack compact-stack">
    <TemporalSummary report={report} role={role} />
    {records(report.features).map((feature, i) => {
      const info = featureInfo(report, i)
      const publication = records(feature.publication_lag)
      const findingKey = role === 'availability' ? 'availability_findings' : 'revision_findings'
      const findings = records(feature[findingKey])
      const alternatives = records(feature.recommended_eligible_alternatives)
      const revisions = revisionRows(report, i)
      const comparisons = Object.values(registry).map(object).filter(item => item.feature_index === i && item.query_mode === 'as_of_latest_comparison')
        .map(item => object(item.details))
      const checks = Object.values(registry).map(object).filter(item => item.feature_index === i &&
        ['recorded_version_check', 'reported_usage_check'].includes(text(item.query_mode)))
      return <div key={i} className="feature-report">
        <div className="feature-report-heading"><h4>{indicatorName(report, i)} <code>{text(info.series_id, '')}</code></h4><Risk status={object(feature.usage_status_by_dimension)[role]} /></div>
        <KeyValues entries={role === 'availability' ? [
          ['Observation period', pair(info.observation_start, info.observation_end)], ['Forecast cutoff', day(report.forecast_cutoff)],
          ['Historical availability', label(feature.historical_availability)], ['Feature eligibility', label(feature.feature_eligibility)],
        ] : [['Observation period', pair(info.observation_start, info.observation_end)], ['Forecast cutoff', day(report.forecast_cutoff)],
          ['Revision exposure', label(feature.revision_exposure)], ['Declared usage', label(info.usage)]]} />
        {role === 'availability' && <AvailabilityTimeline report={report} info={info} publication={publication} alternatives={alternatives} />}
        {role === 'revision' && <RevisionChart rows={revisions} units={info.units} />}
        {role === 'availability' && publication.length > 0 && <FieldTable title="First recorded release and publication lag"
          headers={['Observation', 'Reference period end', 'First recorded release', 'Lag (days)', 'Evidence']}
          values={publication.map((row, index) => [day(row.observation_date), day(row.reference_end), day(row.first_recorded_release), text(row.first_recorded_lag_days),
            <EvidenceLinks key={index} ids={[row.evidence_id]} registry={registry} />])} />}
        {role === 'availability' && alternatives.length > 0 && <FieldTable title="Verified eligible alternatives"
          headers={['Observation date', 'Cutoff', 'PIT value', 'Evidence']}
          values={alternatives.map((row, index) => [day(row.recommended_observation_date ?? list(row.observation_dates)[0]),
            day(row.cutoff), unit(row.point_in_time_value ?? list(row.values)[0], row.units),
            <EvidenceLinks key={index} ids={[row.evidence_id]} registry={registry} />])} />}
        {role === 'revision' && comparisons.filter(item => shown(item.matched)).map((stats, index) => <KeyValues key={index} entries={[
          ['Matched cutoff/comparison observations', text(stats.matched)], ['Changed matched values', stats.matched === 0 ? 'Not measurable' : text(stats.changed)],
          ['Latest values without cutoff evidence', text(list(stats.latest_without_as_of_value).length)], ['Comparison vintage', shown(stats.comparison_vintage) ? day(stats.comparison_vintage) : 'Latest'],
        ]} />)}
        {role === 'revision' && !records(object(report.decision_context).temporal_findings).some(row =>
          row.feature_index === i && row.revision_unquantifiable) && comparisons.some(stats => stats.matched === 0) &&
          <p>No comparable cutoff and comparison values were verified.</p>}
        {role === 'revision' && revisions.length > 0 && <FieldTable title="Point-in-time revision comparison"
          headers={['Observation', 'PIT value', 'Comparison vintage', 'Comparison value', 'Signed change', 'Absolute change', 'Evidence']}
          values={revisions.map((row, index) => [day(row.observation_date), unit(row.point_in_time_value, row.units),
            shown(row.comparison_vintage) ? day(row.comparison_vintage) : 'Latest', unit(row.comparison_value, row.units),
            precise(row.signed_difference), precise(row.absolute_difference), <EvidenceLinks key={index} ids={row.evidence_ids} registry={registry} />])} />}
        {role === 'revision' && checks.length > 0 && <details><summary>Reported usage verification and recorded revisions</summary>
          {checks.map((check, index) => {
            const details = object(check.details)
            return <div key={index} className="report-note">
              <p>{label(check.query_mode)} · {strings(check.observation_dates).map(day).join(', ')} · <EvidenceLinks ids={[check.evidence_id]} registry={registry} /></p>
              {shown(details.revision_provenance_by_date) && <p>{states(details.revision_provenance_by_date)}</p>}
              {!!list(details.versions_introduced_after_cutoff).length && <FieldTable title="Recorded versions introduced after cutoff"
                headers={['Vintage start', 'Vintage end', 'Value']} values={list(details.versions_introduced_after_cutoff).map(item => {
                  const [start, end, value] = list(item)
                  return [day(start), day(end), unit(value, check.units)]
                })} />}
            </div>
          })}
        </details>}
        {findings.map((finding, index) => <div className="report-note" key={index}>
          <p><strong>{label(finding.category)}</strong> · {text(finding.explanation)} <EvidenceLinks ids={finding.evidence_ids} registry={registry} /></p>
          {shown(finding.recommended_action) && <p>{text(finding.recommended_action)}</p>}
        </div>)}
      </div>
    })}
    {role === 'revision' && <p className="field-note">Endpoint comparisons describe observed revision exposure. Matching endpoints can still have different intermediate versions.</p>}
  </div>
}

function Evaluation({ report }: { report: InvestigationReport }) {
  const evaluation = object(report.model_evaluation)
  const metrics = reportMetrics(evaluation)
  const requirements = records(evaluation.metric_requirements)
  const comparisons = records(evaluation.comparisons)
  const ids = list(evaluation.evaluation_ids)
  const model = object(object(report.configuration).model_specification ?? report.conversation?.configuration.model_specification)
  const metricsConfig = object(object(report.configuration).evaluation_configuration ?? report.conversation?.configuration.evaluation_configuration)
  const planning = evaluation.status === 'evaluation_planned'
  return <>
    <KeyValues entries={[
      ['Evaluation mode', label(evaluation.evaluation_mode)], ['Status', label(evaluation.status)],
      ...(planning ? [
        ['Model', text(model.model_type ?? model.custom_model_name)], ['Prediction task', label(model.prediction_task)],
        ['Primary metric', text(metricsConfig.primary_metric)],
        ['Secondary metrics', strings(metricsConfig.secondary_metrics).join(', ') || 'None specified'],
      ] as [string, ReactNode][] : [
        ['Matched or evaluated sample', text(evaluation.sample_size)], ['Readiness', label(evaluation.readiness)],
        ['Controlled experiment verified', yesNo(evaluation.controlled_experiment_verified)],
      ] as [string, ReactNode][]),
    ]} />
    {requirements.length > 0 && <FieldTable title="Metric requirements and readiness"
      headers={['Metric', 'Implementation', 'Status', 'Required inputs', 'Missing inputs', 'Missing parameters']}
      values={requirements.map(row => [text(object(row.definition).display_name ?? row.metric_id), label(row.implementation_status),
        label(row.status), strings(row.required_inputs).join(', ') || 'None reported',
        strings(row.missing_inputs).join(', ') || 'None reported', strings(row.missing_parameters).join(', ') || 'None reported'])} />}
    {metrics.length > 0 && <FieldTable title="Evaluation metrics"
      headers={['Metric', 'Variant', 'Value', 'Units', 'Direction', 'Sample', 'Status', 'Reason']}
      values={metrics.map(row => [text(object(row.definition).display_name ?? row.metric_id), label(row.variant), precise(row.value),
        text(row.units), label(row.optimization_direction), text(row.sample_size), label(row.status), text(row.reason, '—')])} />}
    {comparisons.length > 0 && <>
      <Notice>Matched actual outcomes and applicable cutoff dates were checked by the comparison engine. The observed differences have {label(evaluation.comparison_kind)} scope.</Notice>
      <FieldTable title="Matched prediction comparisons"
        headers={['Metric', 'First variant', 'Second variant', 'First value', 'Second value', 'Signed difference', 'Absolute difference', 'Relative change (%)', 'Status']}
        values={comparisons.map(row => [text(row.metric_id), label(row.first_variant ?? row.first_dataset), label(row.second_variant ?? row.second_dataset),
          precise(row.first_value), precise(row.second_value), precise(row.signed_difference), precise(row.absolute_difference),
          precise(row.relative_difference_percent), label(row.comparison_status)])} />
    </>}
    {ids.length > 0 && <details><summary>{ids.length.toLocaleString('en-US')} evaluated identities</summary>
      <div className="identity-list">{ids.map((id, index) => <code key={index}>{text(id)}</code>)}</div></details>}
    <Bullets values={evaluation.experiment_design_requirements} /><Bullets values={evaluation.issues} /><Bullets values={evaluation.limitations} />
    <p>Evaluation evidence: <EvidenceLinks ids={evaluation.evidence_ids} registry={report.evidence_registry} /></p>
  </>
}

const priorities: Record<string, string> = {
  correct_temporal_risk: 'Correct identified temporal risks',
  evaluate_predictive_contribution: 'Evaluate predictive contribution after correction',
  explore_optional_improvements: 'Explore optional model or feature improvements',
}

function indicatorName(report: InvestigationReport, index: number) {
  const info = featureInfo(report, index)
  return text(info.title ?? info.name ?? info.series_id, `Feature ${index + 1}`)
}

function Correction({ row, report }: { row: Row; report: InvestigationReport }) {
  return <div className="report-visual report-action">
    <h5>{text(row.title)} <code>{text(row.series_id)}</code></h5>
    <p><strong>Replace the unavailable input.</strong> {text(row.period)} ({day(row.observation_date)}) was outside the cutoff information set.</p>
    <p><strong>Eligible observation.</strong> Use {text(row.alternative_period)} ({day(row.alternative_date)}) from the same series,
      with a value of {unit(row.value, row.units)} in the archived vintage as of {day(row.cutoff)}.
      The returned vintage includes that cutoff. <EvidenceLinks ids={[row.alternative_evidence_id]} registry={report.evidence_registry} /></p>
    <p>Moving to an earlier reference period adds lag and may lose information about recent economic conditions. Its predictive usefulness has not been evaluated.</p>
  </div>
}

function OtherCorrection({ item, report }: { item: Row; report: InvestigationReport }) {
  const action = object(item.proposed_action)
  const position = records(report.configuration.feature_inputs).findIndex(row => row.series_id === action.series_id)
  const original = featureInfo(report, position)
  return <div className="report-visual report-action">
    <h5>{position >= 0 ? indicatorName(report, position) : text(item.title)} {shown(action.series_id) && <code>{text(action.series_id)}</code>}</h5>
    <p><strong>Original input.</strong> {position >= 0 ? pair(original.observation_start, original.observation_end) : 'See the supporting evidence.'}</p>
    {shown(action.series_id) && <p><strong>Cutoff-valid input.</strong> {strings(action.observation_dates).join(', ')}
      {' · '}{list(action.values).map(value => unit(value, action.units)).join(', ')} · archived as of {day(action.as_of)}.</p>}
    {item.recommendation_category === 'observation_period_correction'
      ? <p>The same series is measured over an earlier reference period. This adds lag and may reduce timeliness. Predictive usefulness has not been evaluated.</p>
      : <p>A version introduced after the cutoff would give the model information it could not use at that forecast origin. The observation period stays the same; its vintage changes. Predictive usefulness has not been evaluated.</p>}
    <p>Evidence: <EvidenceLinks ids={item.supporting_evidence_ids} registry={report.evidence_registry} /></p>
  </div>
}

function Recommendations({ report }: { report: InvestigationReport }) {
  const context = object(report.decision_context)
  const recommendations = records(object(report.remediation).recommendations)
  const corrections = records(context.corrections)
  const unsuccessful = records(context.alternative_checks).filter(row => row.status === 'no_verified_alternative')
  const displayed = new Set(corrections.map(row => row.alternative_evidence_id))
  const otherCorrections = recommendations.filter(row => row.validation_status === 'verified_data_correction' &&
    !displayed.has(list(row.supporting_evidence_ids)[0]))
  const selected = records(context.priorities)
  const analytical = records(object(report.model_analysis).interventions)
  const candidates = !report.decision_context
    ? recommendations.filter(row => row.validation_status === 'candidate_model_improvement').slice(0, 2)
    : selected.flatMap(priority => recommendations.filter(row => row.recommendation_id === priority.recommendation_id)
      .map(row => ({ ...row, priority: priority.priority }) as Row))
  const unresolved = recommendations.find(row => row.validation_status === 'insufficient_evidence')
  const saved = recommendations.filter(row => row.validation_status === 'experiment_validated_action')
  return <>
    {(corrections.length > 0 || otherCorrections.length > 0) && <div className="recommendation-group">
      <h4>Verified data correction</h4>
      {corrections.slice(0, 5).map((row, index) => <Correction key={index} row={row} report={report} />)}
      {otherCorrections.slice(0, Math.max(0, 5 - corrections.length)).map((row, index) => <OtherCorrection key={index} item={row} report={report} />)}
      {corrections.length + otherCorrections.length > 5 && <p>Additional cutoff-specific corrections are available in Technical Audit Details.</p>}
    </div>}
    {unsuccessful.map((row, index) => <p key={index}><strong>{text(row.title)}.</strong> The earlier-observation search found no eligible value for the {day(row.cutoff)} cutoff.
      {' '}<EvidenceLinks ids={row.search_evidence_ids} registry={report.evidence_registry} /></p>)}
    {analytical.length > 0 && <div className="recommendation-group">
      <h4>Prioritized model modifications</h4>
      <ol className="report-priorities">{analytical.map((row, index) => <li key={index}>
        <p><strong>{text(row.title)}</strong> · Requires empirical validation</p>
        <p>{text(row.rationale)} {shown(row.mechanism) && text(row.mechanism)}</p>
        <p><strong>Trade-off.</strong> {text(row.tradeoffs)}</p>
        {row.category === 'forecast_timing_adjustment' && <p>Consider a later cutoff only if it preserves the required decision lead time.</p>}
        {row.category === 'feature_substitution' && <p>Verify the substitute’s historical availability and measurement before treating it as a replacement.</p>}
        <p><strong>Test.</strong> {text(row.validation)} {text(row.additional_inputs)}</p>
        <EvidenceLinks ids={row.evidence_ids} registry={report.evidence_registry} />
      </li>)}</ol>
    </div>}
    {!analytical.length && candidates.length > 0 && <div className="recommendation-group">
      <h4>Candidate model improvement</h4>
      {object(report.model_analysis).status === 'rule_based_fallback' && <p>Rule-based guidance. Contextual prioritization was unavailable.</p>}
      <ol className="report-priorities">{candidates.map((row, index) => <li key={index}>
        <p><strong>{priorities[text(row.priority)] ?? text(row.title)}</strong></p>
        {row.recommendation_category === 'feature_ablation' ? <p>After correcting the inputs, compare the corrected model with and without each affected feature. Keep the outcomes, forecast dates, and remaining inputs fixed.</p>
          : <><p>{text(row.title)}. {text(row.recommendation_description, '')}</p>
            {row.recommendation_category === 'forecast_timing_adjustment' && <p>Consider this only if a later decision still satisfies the required lead time.</p>}
            {row.recommendation_category === 'feature_substitution' && <p>Check that a candidate measures a comparable concept and was historically available before testing its predictive value.</p>}</>}
        <EvidenceLinks ids={row.supporting_evidence_ids} registry={report.evidence_registry} />
      </li>)}</ol>
    </div>}
    {!corrections.length && !otherCorrections.length && !unsuccessful.length && !candidates.length && !analytical.length && !saved.length &&
      <p>{text(unresolved?.recommendation_description, 'Verify an eligible earlier period or cutoff vintage before changing the input.')}</p>}
    {saved.map((row, index) => {
      const observed = object(row.observed_experiment_result)
      return <Notice key={index}>Predefined public-data experiment · {text(row.title)}.
        {shown(observed.relative_improvement) && <> {percent(Math.abs(Number(observed.relative_improvement)))} relative {Number(observed.relative_improvement) < 0 ? 'deterioration' : 'improvement'}.</>}
        {' '}<EvidenceLinks ids={row.supporting_evidence_ids} registry={report.evidence_registry} />
      </Notice>
    })}
  </>
}

function RecommendationDetails({ report }: { report: InvestigationReport }) {
  const remediation = object(report.remediation)
  const corrections = records(object(report.decision_context).corrections)
  return <>
    {corrections.slice(5).map((row, index) => <Correction key={index} row={row} report={report} />)}
    {records(remediation.recommendations).map((row, index) => <details key={index} className="report-note">
      <summary>{text(row.title)} · {validationLabels[text(row.validation_status)] ?? label(row.validation_status)}</summary>
      <dl className="report-action-technical">
        {[['Affected features', strings(row.affected_features).join(', ')], ['Rationale', text(row.rationale, '')],
          ['Expected mechanism', text(row.expected_mechanism, '')], ['Required inputs', strings(row.required_inputs).join('; ')],
          ['Trade-offs', strings(row.tradeoffs).join('; ')], ['Validation method', text(row.validation_method, '')],
          ...Object.entries(object(row.proposed_action)).map(([key, value]) => [label(key), Array.isArray(value) ? value.map(item => text(item)).join(', ') : text(value)]),
        ].filter(([, value]) => value).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}
      </dl>
      {shown(row.observed_experiment_result) && <KeyValues entries={Object.entries(object(row.observed_experiment_result))
        .filter(([, value]) => typeof value !== 'object').map(([key, value]) => [label(key), precise(value)])} />}
      <p>Evidence: <EvidenceLinks ids={row.supporting_evidence_ids} registry={report.evidence_registry} /></p>
      <Bullets values={row.limitations} />
    </details>)}
    <Bullets values={remediation.limitations} />
  </>
}

function ValidationPlan({ report }: { report: InvestigationReport }) {
  const plan = object(object(report.decision_context).validation_plan)
  const scenarios = records(plan.scenarios)
  return <>
    <h4>Proposed Model Evaluation Plan</h4>
    {scenarios.length > 0 ? <>
      {shown(plan.target) && <p><strong>Prediction target:</strong> {text(plan.target)}</p>}
      <ol className="report-priorities">{scenarios.map((row, index) => <li key={index}><strong>{text(row.title)}</strong><p>{text(row.design)}</p></li>)}</ol>
      {strings(plan.metrics).length > 0 && <p><strong>Primary metric:</strong> {strings(plan.metrics)[0]}
        {strings(plan.metrics).length > 1 && <> · <strong>Secondary metrics:</strong> {strings(plan.metrics).slice(1).join(', ')}</>}</p>}
      <p>{text(plan.alignment)} {text(plan.chronology)}</p>
      <p><strong>Required inputs.</strong> {text(plan.required_inputs)}</p>
      {shown(object(report.model_analysis).validation_focus) &&
        <p><strong>Model-specific validation focus.</strong> {text(object(report.model_analysis).validation_focus)}</p>}
    </> : <p>Supply aligned predictions and actual outcomes on chronological evaluation dates. Review the metric requirements in Technical Audit Details.</p>}
    <p>These comparisons are proposed. No customer model was trained or scored.</p>
  </>
}

function SupportingEvidence({ report }: { report: InvestigationReport }) {
  const cited = new Set(report.evidence_ids)
  const entries = Object.entries(report.evidence_registry).sort(([one], [two]) => Number(cited.has(two)) - Number(cited.has(one)))
  return <div className="evidence-browser">
    <p>{entries.length} evidence records · {cited.size} cited in the report</p>
    {entries.map(([id, value]) => {
      const record = object(value), details = object(record.details)
      const versions = list(record.realtime_intervals)
      const observed = list(record.observed_values)
      const days = strings(record.observation_dates)
      return <details id={evidenceAnchor(id)} className="evidence-record" key={id}>
        <summary><code>{id}</code><span>{text(record.series_id, 'Investigation')}</span><span>{label(record.query_mode)}</span></summary>
        <KeyValues entries={[
          ['Source reference', text(record.source)], ['Forecast cutoff', day(record.forecast_cutoff)],
          ['Retrieved', formatTimestamp(text(record.retrieved_at, ''))], ['Units', text(record.units)],
          ['Verification', label(details.verification_status ?? details.status ?? details.lookup_status ?? details.attribution_status)],
        ]} />
        {days.length > 0 && <FieldTable title={`Dated values for ${id}`} headers={['Observation', 'Value', 'Vintage interval']}
          values={days.map((date, index) => [day(date), precise(observed[index]), versions[index] ?
            pair(list(versions[index])[0], list(versions[index])[1]) : 'Unavailable'])} />}
        <Bullets values={record.limitations} />
      </details>
    })}
  </div>
}

function ExecutionDetails({ report }: { report: InvestigationReport }) {
  const { execution } = report
  return <>
    <KeyValues entries={[
      ['FRED HTTP requests', text(execution.fred_http_requests)], ['Model calls recorded', text(execution.model_calls_recorded)],
      ['Charged tool calls', text(execution.tool_calls_charged)], ['Duration (seconds)', duration(execution.duration_seconds)],
    ]} />
    <FieldTable title="Recorded agent executions" headers={['Specialist', 'Status', 'Started', 'Finished', 'Duration (s)']}
      values={execution.agent_executions.map(agent => {
        const value = object(agent)
        return [names[agent.role], executionLabel(agent.status), formatTimestamp(text(value.started_at, '')),
          formatTimestamp(text(value.finished_at, '')), duration(agent.duration_seconds)]
      })} />
    {!!list(execution.routing).length && <FieldTable title="Agent routing" headers={['Requested specialists', 'Parallel dispatch', 'Follow-up']}
      values={records(execution.routing).map(row => [strings(row.roles).map(role => names[role] ?? role).join(', '),
        yesNo(row.parallel_requested), yesNo(row.follow_up)])} />}
    {Object.keys(execution.token_usage_by_agent ?? {}).length > 0 && <FieldTable title="Recorded token usage"
      headers={['Agent', 'Input tokens', 'Output tokens', 'Thinking tokens', 'Total tokens']}
      values={Object.entries(execution.token_usage_by_agent ?? {}).map(([agent, usage]) => [agent, text(usage.input_tokens), text(usage.output_tokens),
        text(usage.thinking_tokens), text(usage.total_tokens)])} />}
  </>
}

export function InvestigationFailure({ report, retry }: { report?: InvestigationReport | null; retry?: () => void }) {
  const reason = report?.execution_issue
  if (report?.execution_issue_role === 'model_impact') {
    const modelFailure: Record<string, string> = {
      provider_timeout: 'The AI provider timed out during model analysis.',
      investigation_deadline: 'Model analysis reached the investigation deadline.',
      max_tokens: 'The provider reached its generation limit during model analysis.',
      invalid_structured_output: 'The model analyst did not return the required structured analysis.',
      evidence_reference: 'The model analysis could not be linked to the required evidence.',
      validation_failure: 'The contextual model analysis did not pass validation.',
    }
    return <section className="report-failure" aria-label="Investigation recovery">
      <h3>Model analysis could not be completed</h3>
      <p>{modelFailure[text(reason)] ?? 'The model analyst did not finish within the available execution limits.'}</p>
      <p>Any verified historical findings and deterministic evaluation results remain available in this report.</p>
      {retry && <Button onClick={retry}>Retry Investigation</Button>}
    </section>
  }
  return <section className="report-failure" aria-label="Investigation recovery">
    <h3>Investigation could not be completed</h3>
    <p>{reason === 'provider_timeout' ? 'The AI provider did not respond within the allowed time. ChronoGuard could not verify all requested historical evidence.'
      : reason === 'data_retrieval' ? 'The historical data service could not return the evidence needed for this investigation.'
        : reason === 'insufficient_evidence' ? 'The available records do not support a conclusion for all requested observations.'
          : reason === 'scope_validation' ? 'The investigation scope still needs to be corrected before it can be assessed.'
            : 'ChronoGuard could not complete the requested investigation. Review the execution details for recorded outcomes.'}</p>
    <strong>What this means</strong>
    <p>No reliable conclusion can be drawn for the unassessed observations. This does not indicate that your model is safe or that temporal leakage has been confirmed.</p>
    {retry && <Button onClick={retry}>Retry Investigation</Button>}
  </section>
}

const verifiedAvailability: Record<string, string> = {
  not_fully_available: 'was unavailable for at least one examined date',
  available_for_examined_dates: 'was available for the examined dates',
  explicit_missing_component: 'had an explicitly missing value in the historical records',
}
const verifiedRevision: Record<string, string> = {
  difference_detected: 'changed between the examined versions',
  recorded_changes_detected: 'had recorded changes in its archived versions',
  no_difference_in_examined_values: 'showed no difference in the examined values',
}

export function ResearchReport({ report, retry }: { report: InvestigationReport; retry?: () => void }) {
  const { dimensions } = report.configuration
  const config = object(report.configuration)
  const context = object(report.decision_context)
  const features = records(report.features)
  const evaluation = object(report.model_evaluation)
  const historical = historicalRows(report)
  const hasFeatures = features.length > 0 || historical.length > 0
  const hasMetrics = reportMetrics(evaluation).length > 0
  const hasComparison = records(evaluation.comparisons).length > 0
  const recommendations = records(object(report.remediation).recommendations)
  const corrections = features.flatMap((feature, index) => ['not_fully_available', 'explicit_missing_component'].includes(text(feature.historical_availability))
    ? records(feature.recommended_eligible_alternatives)
    .filter(item => text(item.evidence_id) in report.evidence_registry).map(item => ({ item, index })) : [])
  const hasEvidence = Object.keys(report.evidence_registry).length > 0
  const requested = report.task_contract?.unresolved ?? {}
  const scoped = features.flatMap((feature, index) => {
    const info = featureInfo(report, index), name = indicatorName(report, index)
    const cutoff = report.forecast_cutoff ? ' at the ' + day(report.forecast_cutoff) + ' cutoff' : ''
    const observation = shown(info.observation_start) ? ' (' + pair(info.observation_start, info.observation_end) + ')' : ''
    return [
      verifiedAvailability[text(feature.historical_availability)] && name + observation + ' ' + verifiedAvailability[text(feature.historical_availability)] + cutoff + '.',
      verifiedRevision[text(feature.revision_exposure)] && name + ' ' + verifiedRevision[text(feature.revision_exposure)] + cutoff + '.',
    ].filter(Boolean)
  })
  const observedAvailability = features.some(row => Boolean(verifiedAvailability[text(row.historical_availability)]))
    || historical.some(row => row.dimension === 'availability' && ['available', 'not_yet_available', 'explicit_missing'].includes(text(row.availability)))
    || corrections.length > 0
  const observedRevision = features.some(row => Boolean(verifiedRevision[text(row.revision_exposure)]) || row.revision_exposure === 'history_examined')
    || historical.some(row => row.dimension === 'revision' && shown(row.signed_difference))
  const historicalVerified = observedAvailability || observedRevision
  const historicalScopeComplete = (!dimensions.includes('availability') || observedAvailability)
    && (!dimensions.includes('revision') || observedRevision) && report.status === 'completed'
  const failed = report.status === 'execution_failed' || report.status === 'failed'
  const compactFailure = failed && !historicalVerified && !hasMetrics && !hasComparison
  const planning = evaluation.status === 'evaluation_planned'
  const schedule = object(config.historical_schedule)
  const model = object(config.model_specification ?? report.conversation?.configuration.model_specification)
  const scheduleLabel = shown(schedule.start_period) && shown(schedule.end_period)
    ? [label(schedule.frequency), pair(schedule.start_period, schedule.end_period), shown(schedule.offset_days) ? text(schedule.offset_days) + '-day offset' : ''].filter(Boolean).join(' · ')
    : list(report.schedule).length ? 'Historical schedule' : 'Not applicable'
  const modelLabel = [model.model_type ?? model.custom_model_name, model.prediction_task, model.prediction_target].filter(shown).map(label).join(' · ')
  const base = reportFilename(report)
  const diagnosed = records(context.temporal_findings)
  const implicationNotes = records(context.implications)
  const analytical = object(report.model_analysis)
  const modelImplications = records(analytical.implications)
  const evaluationMissing = Object.keys(requested).some(key => key.startsWith('evaluation_') || key.startsWith('metric:'))
  const actionMissing = 'model_modifications' in requested || 'data_corrections' in requested
  const impactMissing = 'model_reasoning' in requested || 'model_impact' in requested
  const temporal = dimensions.some(role => role !== 'model_impact')
  const hasImpact = modelImplications.length > 0 || impactMissing || dimensions.includes('model_impact') &&
    (implicationNotes.length > 0 || hasComparison || evaluation.evaluation_mode === 'predefined_experiment')
  const hasActions = actionMissing || records(context.alternative_checks).some(row => row.status === 'no_verified_alternative') ||
    records(analytical.interventions).length > 0 || recommendations.length > 0 ||
    records(context.corrections).length > 0 || !report.decision_context && corrections.length > 0
  const hasEvaluation = Boolean(report.model_evaluation) || evaluationMissing
  const validationLabel = planning || 'evaluation_plan' in requested ? 'Model Validation Plan' : 'Evaluation Results'
  const comparedRevisions = features.flatMap((_, index) => revisionRows(report, index).filter(row =>
    shown(row.point_in_time_value) && shown(row.comparison_value)).map(row => ({ row, index })))
  const findings = diagnosed.length ? [] : [
    ...scoped,
    ...(historical.length ? [historical.length + ' per-cutoff results are recorded. Open Technical Audit Details to review assessed and unresolved observations.'] : []),
  ].slice(0, 5)
  const headings = [
    ['report-summary', 'Executive Findings'],
    ...(!compactFailure && temporal ? [['report-temporal', 'Temporal Risk Analysis']] : []),
    ...(hasImpact ? [['report-implications', 'Implications for Your Model']] : []),
    ...(hasActions ? [['report-remediation', 'Data and Model Modification']] : []),
    ...(hasEvaluation ? [['report-evaluation', validationLabel]] : []),
    ['report-technical', 'Technical Audit Details'],
  ]
  return <article className="panel research-report" data-testid="live-report" aria-labelledby="report-preview">
    <div className="panel-header"><div><h2 id="report-preview"><FileSearch size={19} aria-hidden />Model Reliability Report</h2>
      <p>{report.objective?.length ? report.objective.map(label).join(', ') : 'Research findings and supporting evidence'}</p></div>
      <span className="page-state">{executionLabel(report.status)}</span></div>
    <div className="report-body">
      {Object.keys(requested).length > 0 && <Notice tone="warning">
        <strong>Requested work remains unresolved.</strong>
        <ul>{Object.entries(requested).map(([key, reason]) =>
          <li key={key}>{label(key)} · {reason.includes(' ') ? reason : label(reason)}</li>)}</ul>
      </Notice>}
      {(failed || report.execution_issue_role === 'model_impact' || report.execution_issue === 'provider_timeout' || report.execution_issue === 'data_retrieval') &&
        <InvestigationFailure report={report} retry={retry} />}
      <div className="button-row report-downloads">
        <Button variant="secondary" onClick={() => download(base + '.json', JSON.stringify(report, null, 2), 'application/json')}><Download size={15} aria-hidden />Download report JSON</Button>
        {hasFeatures && <Button variant="secondary" onClick={() => download(base + '-features.csv', featureCsv(report), 'text/csv')}>Download feature CSV</Button>}
        {hasMetrics && <Button variant="secondary" onClick={() => download(base + '-metrics.csv', metricCsv(report), 'text/csv')}>Download metric CSV</Button>}
        {hasComparison && <Button variant="secondary" onClick={() => download(base + '-comparisons.csv', comparisonCsv(report), 'text/csv')}>Download comparison CSV</Button>}
      </div>
      <nav className="report-nav" aria-label="Report sections">{headings.map(([id, title]) => <a className="text-link" key={id} href={'#' + id} onClick={() => revealReportTarget(id)}>{title}</a>)}</nav>
      <Section id="report-summary" title="01 — Executive Findings">
        <KeyValues entries={[
          ['Scope', dimensions.map(item => names[item]).join(', ') || 'Unavailable'],
          [report.forecast_cutoff ? 'Forecast cutoff' : 'Schedule', report.forecast_cutoff ? day(report.forecast_cutoff) : scheduleLabel],
          ...(modelLabel ? [['Model', modelLabel]] as [string, ReactNode][] : []),
          ...(hasEvidence ? [['Evidence coverage', `${report.evidence_ids.length} cited records of ${Object.keys(report.evidence_registry).length} collected`]] as [string, ReactNode][] : []),
          ...(dimensions.includes('model_impact') && evaluation.evaluation_mode !== 'predefined_experiment' ?
            [['Customer performance', hasMetrics || hasComparison ? 'Computed from supplied predictions' : 'Not evaluated']] as [string, ReactNode][] : []),
          ...(compactFailure && temporal ? [['Historical evidence', 'Not verified']] as [string, ReactNode][] : []),
        ]} />
        {!compactFailure && report.status !== 'completed' && <Notice tone="warning">Results cover the evidence verified so far.</Notice>}
        {diagnosed.length > 0 && <p><strong>{[...new Set(diagnosed.map(row => text(row.title)))].join(' and ')}</strong>
          {' '}had observation periods that were unavailable at the historical cutoff. {records(context.corrections).length > 0
            ? 'Use verified cutoff-valid observations before comparing forecast accuracy.'
            : 'Verify historically eligible inputs before comparing forecast accuracy.'}</p>}
        {diagnosed.length === 0 && comparedRevisions.some(({ row }) => Number(row.signed_difference) !== 0) &&
          <p>Some matched archived values changed. Reconstruct the available vintage at each historical cutoff before evaluating the forecasts.</p>}
        {planning && diagnosed.length === 0 && <p>Compare the proposed variants using matched forecast dates and realized outcomes.</p>}
      </Section>
      {!compactFailure && temporal && <Section id="report-temporal" title="02 — Temporal Risk Analysis">
          {diagnosed.length > 0 && <ul className="report-findings">{diagnosed.slice(0, 5).map((row, index) => <li key={index}>
            <strong>{text(row.title)}</strong> <code>{text(row.series_id)}</code>
            <p>{text(row.period)} ({day(row.observation_date)}) had no available value at the {day(row.cutoff)} cutoff.
              {shown(row.first_recorded_release) && <> First release recorded by ALFRED: {day(row.first_recorded_release)}.</>}
              {shown(row.publication_lag_days) && <> Publication lag from period end: {text(row.publication_lag_days)} days.</>}
              {shown(row.release_distance_days) && Number(row.release_distance_days) > 0 && <> This was {text(row.release_distance_days)} days after the cutoff.</>}
              {' '}<EvidenceLinks ids={strings(row.evidence_ids).slice(0, 2)} registry={report.evidence_registry} /></p>
          </li>)}</ul>}
          {diagnosed.length > 5 && <p>{diagnosed.length} unavailable observation and cutoff pairs were verified. See the technical records for the full scope.</p>}
          {diagnosed.some(row => row.revision_unquantifiable) && <p>Revision exposure could not be quantified for {[
            ...new Set(diagnosed.filter(row => row.revision_unquantifiable).map(row => text(row.title))),
          ].join(' and ')} where the requested observation had no cutoff value to match. Correct historical availability before evaluating revision differences.</p>}
          {comparedRevisions.length > 0 && <ul className="report-findings">{comparedRevisions.slice(0, 5).map(({ row, index }, position) => <li key={position}>
            <strong>{indicatorName(report, index)}</strong> · {day(row.observation_date)}.
            {' '}Cutoff value {unit(row.point_in_time_value, row.units)}, comparison value {unit(row.comparison_value, row.units)},
            signed change {unit(row.signed_difference, row.units)}. <EvidenceLinks ids={row.evidence_ids} registry={report.evidence_registry} />
          </li>)}</ul>}
          {list(report.historical_results).flatMap(value => {
            const batch = object(value)
            return Object.values(object(batch.summaries)).map(value => ({ role: batch.role, item: object(value) }))
          }).slice(0, 5).map(({ role, item }, index) => {
            const stats = object(item.statistics)
            const position = features.findIndex((_, featureIndex) => featureInfo(report, featureIndex).series_id === item.series_id)
            return <p key={index}><strong>{position >= 0 ? indicatorName(report, position) : text(item.series_id)}.</strong>{' '}
              {role === 'availability' ? <>{text(stats.assessed)} of {text(stats.requested)} requested observations assessed.
                {' '}{percent(stats.historical_availability_rate)} available among assessed observations.
                {shown(stats.lag_median_days) && <> Median publication lag: {text(stats.lag_median_days)} days.</>}</>
                : <>{text(stats.matched)} of {text(stats.requested)} requested observations had matched vintages.
                  {Number(stats.matched) > 0 && <> {text(stats.changed)} changed. Maximum absolute revision: {unit(stats.maximum_absolute_difference, stats.magnitude_units)}.</>}</>}
            </p>
          })}
          {findings.length > 0 ? <Bullets values={findings} />
            : !diagnosed.length && temporal && !historicalVerified && <p>The available archive and retrieval evidence do not establish the requested historical observations.</p>}
          {features.some((_, index) => featureInfo(report, index).usage === 'unknown') &&
            <p>Historical availability and revisions can be assessed independently of what the model actually used. Actual usage was not established for inputs without provenance.</p>}
          {features.length > 0 && <details><summary>Feature risk overview</summary>
            <FieldTable title="Feature risk findings" headers={['Indicator', 'Availability', 'Eligibility', 'Revision exposure', 'Actual usage risk']}
              values={features.map((feature, index) => [<span key={index}>{indicatorName(report, index)} <code>{text(featureInfo(report, index).series_id, '')}</code></span>,
                label(feature.historical_availability), label(feature.feature_eligibility), label(feature.revision_exposure),
                <Risk key={index} status={feature.actual_leakage_status} />])} /></details>}
      </Section>}
        {hasImpact && <Section id="report-implications" title="03 — Implications for Your Model">
          {impactMissing && <Notice tone="warning">{text(analytical.limitation, 'The requested model analysis was not delivered. Review the available temporal findings and execution details.')}</Notice>}
          {modelImplications.map((row, index) => <div className="report-note" key={index}>
            {shown(row.interpretation) && <p>{text(row.interpretation)}</p>}
            <p><strong>Model hypothesis.</strong> {text(row.mechanism)}
              {' '}{strings(row.evidence_ids).length > 0 && <EvidenceLinks ids={row.evidence_ids} registry={report.evidence_registry} />}</p>
          </div>)}
          {!modelImplications.length && analytical.status === 'rule_based_fallback' && implicationNotes.length > 0 && <p><strong>Rule-based interpretation</strong></p>}
          {!modelImplications.length && implicationNotes.map((row, index) => <p key={index}>{text(row.text)}
            {' '}<EvidenceLinks ids={strings(row.evidence_ids).slice(0, 2)} registry={report.evidence_registry} /></p>)}
          {hasComparison && <p>{evaluation.controlled_experiment_verified ? 'The matched comparison was verified for the reported controlled experiment.'
            : 'The matched differences describe the supplied forecasts. Attributing them to temporal leakage requires independently verified controls.'}</p>}
          {evaluation.evaluation_mode === 'predefined_experiment'
            ? <p>These results apply to the saved public-data experiment. Customer-model performance remains unknown.</p>
            : (modelImplications.length > 0 || implicationNotes.length > 0) && <p>{hasMetrics || hasComparison
              ? 'The supplied predictions do not isolate the effect of the timing mismatch.'
              : 'The effect on predictive performance and the direction or size of any metric change remain unknown.'}</p>}
        </Section>}
        {hasActions && <Section id="report-remediation" title="04 — Data and Model Modification">
          {actionMissing && <Notice tone="warning">{requested.model_modifications ?? requested.data_corrections}</Notice>}
          {!report.decision_context && !report.remediation ? corrections.map(({ item, index }, position) =>
            <OtherCorrection report={report} key={position} item={{ title: 'Use a historically eligible observation',
              recommendation_category: 'observation_period_correction', supporting_evidence_ids: [item.evidence_id],
              proposed_action: { series_id: featureInfo(report, index).series_id, observation_dates: [item.recommended_observation_date ?? list(item.observation_dates)[0]],
                values: [item.point_in_time_value ?? list(item.values)[0]], units: item.units, as_of: item.cutoff } }} />)
            : <Recommendations report={report} />}
        </Section>}
        {hasEvaluation && <Section id="report-evaluation" title={`05 — ${validationLabel}`}>
          {evaluationMissing && <Notice tone="warning">{requested.evaluation_results ?? requested.evaluation_plan ?? 'A requested metric is unavailable.'}</Notice>}
          {planning ? <ValidationPlan report={report} /> : report.model_evaluation != null && <Evaluation report={report} />}
        </Section>}
      <details id="report-technical" className="report-technical" open={compactFailure || undefined}>
        <summary><strong>Technical Audit Details</strong></summary>
        {!compactFailure && dimensions.includes('availability') && <Section id="report-availability" title="Publication Lag Analysis"><FeatureResults report={report} role="availability" /></Section>}
        {!compactFailure && dimensions.includes('revision') && <Section id="report-revision" title="Data Revision Analysis"><FeatureResults report={report} role="revision" /></Section>}
        {planning && <Section id="report-metric-requirements" title="Metric Readiness and Validation Requirements"><Evaluation report={report} /></Section>}
        {(recommendations.length > 0 || records(context.corrections).length > 5) && <Section id="report-action-details" title="Recommendation Details"><RecommendationDetails report={report} /></Section>}
        <Section id="report-limitations" title="Validation & Limitations">
          <KeyValues entries={[
            ['Scope validation', config.validation_status === 'verified' ? 'Passed' : executionLabel(text(config.validation_status, 'Not recorded'))],
            ...(temporal && !compactFailure ? [['Historical evidence', historicalVerified ? historicalScopeComplete ?
              'Verified for examined results' : 'Partially verified' : 'Not verified']] as [string, ReactNode][] : []),
          ]} />
          <Bullets values={report.clarification} /><Bullets values={report.limitations} />
        </Section>
        {hasEvidence && <Section id="report-evidence" title="Supporting Evidence"><SupportingEvidence report={report} /></Section>}
        <Section id="report-execution" title="Execution & Usage"><details open={compactFailure}><summary>Recorded routing and resource usage</summary><ExecutionDetails report={report} /></details></Section>
      </details>
    </div>
  </article>
}
