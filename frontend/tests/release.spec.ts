import { once } from 'node:events'
import { createServer } from 'node:http'
import { expect, test } from '@playwright/test'

test('reconnects native EventSource, resumes by ID, and never resubmits the audit', async ({ page, baseURL }) => {
  const runId = '45'.repeat(16)
  const path = '/api/v1/audits/' + runId
  const at = '2026-12-07T20:00:00.000Z'
  const reconnectHeaders: (string | string[] | undefined)[] = []
  let posts = 0
  const message = (id: number, event: string) => 'id: ' + id + '\ndata: ' + JSON.stringify({ event, at }) + '\n\n'
  const fixture = createServer(async (request, response) => {
    const url = new URL(request.url ?? '/', 'http://127.0.0.1')
    if (request.method === 'POST') posts += 1
    if (url.pathname === path + '/events') {
      reconnectHeaders.push(request.headers['last-event-id'])
      response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' })
      response.end(reconnectHeaders.length === 1
        ? 'retry: 40\n' + message(1, 'run_started') + message(2, 'scope_validated')
        : message(2, 'scope_validated') + message(3, 'report_available'))
      return
    }
    if (url.pathname.startsWith('/api/v1/')) {
      const finished = reconnectHeaders.length > 1
      let json: unknown = { status: 'operational' }
      if (url.pathname === path) json = { run_id: runId, status: finished ? 'completed' : 'running',
        report_available: finished, error: null, accepted_at: at, started_at: at, finished_at: finished ? at : null }
      if (url.pathname === path + '/report') json = {
        run_id: runId, status: 'completed', configuration: { dimensions: ['model_impact'] },
        features: [], evidence_ids: [], evidence_registry: {}, execution: { agent_executions: [] }, limitations: [],
      }
      response.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(json))
      return
    }
    try {
      const upstream = await fetch(new URL(url.pathname + url.search, baseURL))
      response.writeHead(upstream.status, { 'Content-Type': upstream.headers.get('content-type') ?? 'application/octet-stream' })
      response.end(Buffer.from(await upstream.arrayBuffer()))
    } catch {
      response.writeHead(502).end()
    }
  })
  fixture.listen(0, '127.0.0.1')
  try {
    await once(fixture, 'listening')
    const address = fixture.address()
    if (!address || typeof address === 'string') throw new Error('Expected a local TCP address.')
    await page.addInitScript(id => sessionStorage.setItem('chronoguard.active-run', id), runId)
    await page.goto('http://127.0.0.1:' + address.port + '/audit?mode=evaluation&stage=review')
    await expect(page.getByTestId('live-report')).toBeVisible()
    await page.locator('.execution-details > summary').click()
    const trace = page.getByRole('list', { name: 'Observed backend events' })
    for (const event of ['run started', 'scope validated', 'report available']) {
      await expect(trace.getByText(event, { exact: true })).toHaveCount(1)
    }
    expect(reconnectHeaders).toEqual([undefined, '2'])
    expect(posts).toBe(0)
  } finally {
    fixture.close()
    fixture.closeAllConnections()
  }
})
