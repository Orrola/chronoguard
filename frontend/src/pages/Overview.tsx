import { ArrowDown, ArrowRight, ChartNoAxesCombined, FileCheck2, GitBranch, ScanLine, ShieldCheck, Target } from 'lucide-react'
import { ActionLink, SectionHeader } from '../components/ui'

const workflow = [
  { title: 'Detect', icon: ScanLine, detail: 'Identify potential publication-lag and data-revision risks.' },
  { title: 'Diagnose', icon: FileCheck2, detail: 'Verify historical availability, eligibility, and vintage evidence.' },
  { title: 'Correct', icon: ShieldCheck, detail: 'Identify historically valid observations and data versions.' },
  { title: 'Recommend', icon: GitBranch, detail: 'Propose evidence-grounded data and model improvements.' },
  { title: 'Validate', icon: Target, detail: 'Evaluate corrective actions against appropriate historical and out-of-time evidence, where available.' },
]

const capabilities = [
  { title: 'Detect Temporal Data Risks', icon: ScanLine, detail: 'Identify economic observations released after a historical forecast cutoff and detect exposure to data revisions that may compromise model evaluation.' },
  { title: 'Evaluate Model Reliability', icon: ChartNoAxesCombined, detail: 'Assess the implications of temporal data risks through task-specific evaluation metrics, matched prediction comparisons, and point-in-time research methods.' },
  { title: 'Recommend Corrective Actions', icon: ShieldCheck, detail: 'Identify historically eligible data alternatives and propose model-specific improvement strategies that can be independently evaluated and validated.' },
]

const paths = [
  { title: 'Conventional Backtest', tone: 'amber', steps: ['Latest available dataset', 'Later releases and revised values', 'Potentially misleading model evaluation'] },
  { title: 'ChronoGuard-Audited Evaluation', tone: 'teal', steps: ['Historically available information', 'Eligible observations and valid vintages', 'More trustworthy model evaluation'] },
]

export function Overview() {
  return <div className="overview page-stack">
    <header className="hero">
      <div className="hero-copy">
        <p className="eyebrow"><span />AI-POWERED MODEL RELIABILITY INTELLIGENCE</p>
        <h1>Build more reliable time-series models.</h1>
        <p className="hero-description">ChronoGuard is an AI-powered model reliability platform that investigates temporal data leakage, verifies what information was available at historical decision points, and helps researchers evaluate model risk and identify evidence-grounded improvements.</p>
        <p className="hero-support">Our focus is not forecasting the future, but ensuring that the models used to forecast it can be trusted.</p>
        <p className="field-note hero-audience">Built for data scientists, quantitative researchers, and financial modeling teams.</p>
        <div className="button-row"><ActionLink to="/audit">Start an Investigation</ActionLink></div>
      </div>
      <figure className="integrity-diagram" aria-labelledby="integrity-title">
        <figcaption id="integrity-title">The Information Integrity Gap</figcaption>
        <div className="integrity-paths">{paths.map(({ title, tone, steps }) => <div className={'integrity-path integrity-path--' + tone} key={title}>
          <h2>{title}</h2>
          <ol>{steps.map((step, index) => <li key={step}>{index > 0 && <ArrowDown size={14} aria-hidden />}<span>{step}</span></li>)}</ol>
        </div>)}</div>
        <div className="integrity-join"><ShieldCheck size={16} aria-hidden /> Information integrity shapes model reliability</div>
        <p>A reliable backtest must use information that was available when the original prediction or decision was made.</p>
      </figure>
    </header>
    <section className="page-stack compact-stack" aria-labelledby="capability-title">
      <h2 id="capability-title">What ChronoGuard does</h2>
      <div className="product-capabilities">{capabilities.map(({ title, icon: Icon, detail }) => <article className="panel capability-card" key={title}>
        <span className="icon-tile"><Icon size={19} aria-hidden /></span><h3>{title}</h3><p>{detail}</p>
      </article>)}</div>
    </section>
    <section aria-label="From risk detection to reliable decisions" className="workflow-section">
      <SectionHeader title="From risk detection to reliable decisions" />
      <ol className="workflow-list">{workflow.map(({ title, icon: Icon, detail }, index) =>
        <li key={title}>
          <span className="workflow-icon"><Icon size={18} strokeWidth={1.8} aria-hidden /></span>
          <div><strong>{title}</strong><p>{detail}</p></div>
          {index < workflow.length - 1 && <ArrowRight className="workflow-arrow" size={15} aria-hidden />}
        </li>
      )}</ol>
    </section>
  </div>
}
