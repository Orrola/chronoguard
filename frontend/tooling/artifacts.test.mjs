import { test } from 'node:test'
import assert from 'node:assert/strict'
import { cpSync, mkdtempSync, appendFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { loadWorkspaceArtifacts, sources } from './artifacts.mjs'

const root = fileURLToPath(new URL('../..', import.meta.url))

test('projects matched cohorts and preserves the adverse 2026 result', () => {
  const { experiment, indicators } = loadWorkspaceArtifacts(root)
  assert.equal(experiment.historical.status, 'available')
  assert.equal(experiment.outOfTime.status, 'available')
  const historical = experiment.historical.data
  const outOfTime = experiment.outOfTime.data
  assert.deepEqual(historical.models.map(model => model.metrics.rmse.toFixed(6)), ['0.836377', '1.146983', '1.167916', '1.055837'])
  assert.deepEqual(outOfTime.models.map(model => model.metrics.rmse.toFixed(6)), ['0.941767', '0.945647'])
  assert.equal(historical.sampleSize, 19)
  assert.equal(outOfTime.sampleSize, 3)
  assert.ok(historical.rmseChange < 0 && outOfTime.rmseChange > 0)
  assert.equal(outOfTime.quarters.at(-1).actual, null)
  assert.equal(outOfTime.quarters[0].targetStart, '2026-01-01')
  assert.ok(indicators.data.some(row => row.id === 'GS10' && row.archive))
})

test('reports missing sources explicitly', () => {
  const { experiment, indicators } = loadWorkspaceArtifacts(join(root, '_absent_artifacts_'))
  assert.equal(experiment.historical.status, 'unavailable')
  assert.equal(experiment.outOfTime.status, 'unavailable')
  assert.equal(indicators.status, 'unavailable')
})

test('rejects a changed historical artifact without hiding the valid 2026 cohort', () => {
  const copy = mkdtempSync(join(tmpdir(), 'chronoguard-data-'))
  try {
    for (const source of Object.values(sources)) cpSync(join(root, source), join(copy, source))
    appendFileSync(join(copy, sources.historical), ' ')
    const { experiment } = loadWorkspaceArtifacts(copy)
    assert.equal(experiment.historical.status, 'unavailable')
    assert.equal(experiment.outOfTime.status, 'available')
  } finally {
    rmSync(copy, { recursive: true })
  }
})
