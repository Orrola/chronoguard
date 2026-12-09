import { Button } from './ui'

export function InvestigationAccess({ state, startNew, reuse }: {
  state: 'expired' | 'session_lost' | 'unavailable'; startNew: () => void; reuse?: () => void
}) {
  const title = state === 'expired' ? 'This investigation has expired.'
    : state === 'session_lost' ? 'This workspace session has ended.' : 'The report is unavailable.'
  return <section className="panel conversation-turn" aria-labelledby="investigation-access-title">
    <h2 id="investigation-access-title">{title}</h2>
    <p>{state === 'expired' ? 'Its report is no longer available in the current session. Start a new investigation to generate updated findings.'
      : state === 'session_lost' ? 'The server no longer recognizes this browser session. This can happen after a server restart. Start a new investigation to continue.'
        : 'This investigation is still in your session, but there is no retrievable report.'}</p>
    <div className="button-row">
      <Button onClick={startNew}>Start new investigation</Button>
      {reuse && <Button variant="secondary" onClick={reuse}>Reuse research question</Button>}
    </div>
  </section>
}
