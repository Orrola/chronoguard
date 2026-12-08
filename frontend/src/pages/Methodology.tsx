import { ArrowUpRight, BookOpen, ChevronRight } from 'lucide-react'
import { EvidenceReference, PageHeader } from '../components/ui'

const topics = [
  { id: 'temporal-leakage', name: 'Temporal data leakage',
    description: 'A historical forecast can inadvertently use information that was unavailable at the forecast cutoff. ChronoGuard assesses this problem for specified public economic observations and vintages.' },
  { id: 'publication-lag', name: 'Publication lag risk · R01',
    description: 'An observation period may end before its first recorded release. The audit checks whether the requested observation was available by the cutoff and can return evidence for an earlier eligible period.' },
  { id: 'data-revision', name: 'Data revision risk · R02',
    description: 'Later releases can revise historical values. The audit verifies the historical archive and distinguishes a version that was already valid at the cutoff from a later value that was unavailable to the model.' },
  { id: 'period-and-vintage', name: 'Observation period versus data vintage',
    description: 'An observation period describes when the underlying quantity was measured. A vintage identifies a version available at a particular time. A forecast cutoff limits the available information, while a forecast horizon identifies the target period.' },
  { id: 'pit-evaluation', name: 'Point-in-time evaluation',
    description: 'Historical features use verified eligible observations and cutoff-valid versions. Comparable predictions require aligned target periods, outcomes, and observation identities.' },
  { id: 'experiment-design', name: 'Model A/B/C/D experimental design',
    description: 'A uses current observations and latest vintages. B uses eligible observations with latest vintages. C uses eligible observations and historical vintages. D evaluates a model-selection procedure under the same point-in-time constraints as C.' },
  { id: 'remediation', name: 'Risk-aware remediation',
    description: 'The saved experiment tests chronological feature ablation, standard Ridge, and Ridge with fold-local revision exposure weights. The C → D comparison evaluates an intervention on matched forecasts.' },
  { id: 'agent-architecture', name: 'Agent architecture',
    description: 'Lead routes scoped work to the Availability Auditor, Revision Auditor, and Model Impact Analyst. The observable record contains checked evidence and execution events.' },
  { id: 'evaluation-protocol', name: 'Evaluation protocol',
    description: 'The saved remediation protocol uses expanding windows, inner-fold selection, and matched metrics. The historical panel is retrospective. The supplementary 2026 panel scores fully completed target quarters only.' },
  { id: 'scope', name: 'Scope and limitations',
    description: 'The audit is scoped to the requested public data, historical archive, and evidence. Historical results do not guarantee future performance. The platform does not establish every form of leakage, causal effects, or performance on an unvalidated custom model.' },
]

export function Methodology() {
  return <div className="page-stack">
    <PageHeader title="Methodology" action={<span className="page-state"><BookOpen size={15} aria-hidden />Research reference</span>}>
      Definitions, evidence boundaries, and the experimental controls used in ChronoGuard.
    </PageHeader>
    <div className="methodology-layout">
      <aside className="panel methodology-index"><h2>On this page</h2>
        <nav aria-label="Methodology topics">{topics.map(topic => <a href={`#${topic.id}`} key={topic.id}>{topic.name}<ChevronRight size={13} aria-hidden /></a>)}<a href="#references">References<ChevronRight size={13} aria-hidden /></a></nav>
      </aside>
      <article className="panel methodology-body">
        {topics.map(topic => <section key={topic.id} id={topic.id}><h2>{topic.name}</h2><p>{topic.description}</p></section>)}
        <section id="references"><h2>References</h2><p>Official public data documentation and repository research contracts.</p>
          <ul className="reference-links">
            <li><a className="text-link" href="https://fred.stlouisfed.org/docs/api/fred/">FRED API documentation <ArrowUpRight size={14} aria-hidden /></a></li>
            <li><a className="text-link" href="https://alfred.stlouisfed.org/">ALFRED vintage archive <ArrowUpRight size={14} aria-hidden /></a></li>
          </ul>
          <div className="source-list"><EvidenceReference path="evals/MODEL_EVALUATION_CONTRACT.md" />
            <EvidenceReference path="evals/REMEDIATION_CONTRACT.md" /><EvidenceReference path="data/remediation/remediation_protocol.json" /></div>
        </section>
      </article>
    </div>
  </div>
}
