import assert from 'node:assert/strict'
import { test } from 'node:test'
import { comparisonCsv, csv, featureCsv, metricCsv, spreadsheetCell } from '../src/lib/exportData.ts'
import { mappedPredictions, readPredictionCsv, suggestMapping } from '../src/lib/predictionCsv.ts'
import { loadWorkspaceArtifacts } from './artifacts.mjs'
import { fileURLToPath } from 'node:url'

const configuration = { binary: false, comparison: false, requiresCutoff: false, metrics: [], parameters: {} }
const dataset = (text, variant = 'naive') => {
  const file = readPredictionCsv(text)
  return { ...file, name: 'fixture', columns: suggestMapping(file.headers), variant }
}

test('parses quoted CSV cells and preserves exact evaluation identities', () => {
  const input = dataset('\ufeffid,actual,prediction\r\n"a, 1",1,2\r\n" a ",2,2\r\n')
  const result = mappedPredictions([input], configuration)
  assert.deepEqual(result.issues, [])
  assert.deepEqual(result.outputs[0].evaluation_ids, ['a, 1', ' a '])
  assert.deepEqual(result.outputs[0].y_pred, [2, 2])
})

test('rejects malformed and excessive CSV without truncation', () => {
  for (const value of ['', 'id,value\n', 'id,id\na,1', 'id,a\na', 'id,a\n"x,5', 'id,a\na,1\n\nb,2']) {
    assert.throws(() => readPredictionCsv(value), Error)
  }
  assert.throws(() => readPredictionCsv('id,x\n' + 'a,1\n'.repeat(10_001)), /10,000/)
})

test('rejects nonfinite values, duplicate identities, invalid dates, and mismatched outcomes', () => {
  const check = text => mappedPredictions([dataset(text)], configuration).issues.join(' ')
  assert.match(check('id,actual,prediction\na,1,Infinity'), /finite/)
  assert.match(check('id,actual,prediction\na,1,2\na,2,2'), /duplicates/)
  assert.match(check('id,actual,prediction,cutoff\na,1,2,2023-02-29'), /valid YYYY-MM-DD/)
  const first = dataset('id,actual,prediction\na,1,2\nb,2,2')
  const other = dataset('id,actual,prediction\nb,2,3\na,2,1', 'point_in_time')
  assert.match(mappedPredictions([first, other], { ...configuration, comparison: true, target: 'Outcome', units: 'Units' }).issues.join(' '), /outcomes/)
})

test('maps probability-based binary metrics without deriving probabilities from hard labels', () => {
  const definition = { metric_id: 'log_loss', required_inputs: ['y_true', 'y_probability'], required_parameters: ['positive_label'], display_name: 'Log Loss' }
  const settings = { ...configuration, binary: true, metrics: [definition], parameters: { log_loss: { positive_label: 'up' } } }
  const hard = dataset('actual,prediction\nup,up\ndown,down')
  assert.match(mappedPredictions([hard], settings).issues.join(' '), /map predicted probability/)
  assert.match(mappedPredictions([dataset('actual,probability\nup,1.1\ndown,0')], settings).issues.join(' '), /between 0 and 1/)
  const valid = mappedPredictions([dataset('actual,probability\nup,0.9\ndown,0.1')], settings)
  assert.deepEqual(valid.issues, [])
  assert.deepEqual(valid.outputs[0].y_true, ['up', 'down'])
  assert.equal(valid.outputs[0].y_pred, undefined)
})

test('validates threshold-driven hard-label metrics and distinct matched temporal variants', () => {
  const definition = { metric_id: 'f1', required_inputs: ['y_true', 'y_pred or explicit threshold and scores or probabilities'],
    required_parameters: ['positive_label'], display_name: 'F1' }
  const settings = { ...configuration, binary: true, metrics: [definition], parameters: { f1: { positive_label: 'up', threshold: .5 } } }
  const input = dataset('actual,score\nup,0.9\ndown,0.1')
  assert.deepEqual(mappedPredictions([input], settings).issues, [])
  assert.match(mappedPredictions([input, input], { ...settings, comparison: true, target: 'Outcome', units: 'Label' }).issues.join(' '), /distinct/)
})

test('exports missing values as empty cells and neutralizes spreadsheet formulas', () => {
  assert.equal(spreadsheetCell('  =1+1'), '"\'  =1+1"')
  assert.equal(spreadsheetCell('@A1'), '"\'@A1"')
  assert.equal(spreadsheetCell('-1.5'), '"-1.5"')
  assert.equal(spreadsheetCell('\talert'), '"\'\talert"')
  assert.equal(csv(['value', 'status'], [[null, 'unavailable']]), '"value","status"\r\n,"unavailable"\r\n')
})

test('preserves observation dates, evidence, matched values and unavailable metrics in exports', () => {
  const report = { configuration: { dimensions: ['revision'] }, schedule: [{ identity: '1' }], features: [],
    historical_results: [{ role: 'revision', rows: [{ schedule: { series_id: 'UNRATE', observation_date: '2024-01-01', forecast_cutoff: '2024-02-15' },
      comparison_vintage: '2024-03-01', point_in_time_value: null, units: 'Percent', risk: { status: 'INSUFFICIENT_EVIDENCE' }, evidence_ids: ['E01'] }] }],
    model_evaluation: { metrics: [{ metric_id: 'r_squared', value: null, status: 'undefined' }],
      sample_size: 3, comparison_kind: 'descriptive', comparisons: [{ metric_id: 'rmse', signed_difference: -1 }] } }
  const features = featureCsv(report)
  for (const expected of ['UNRATE', '2024-01-01', '2024-02-15', '2024-03-01', 'INSUFFICIENT_EVIDENCE', 'E01']) assert.ok(features.includes(expected))
  assert.match(metricCsv(report), /"r_squared",,,,,"undefined"/)
  assert.match(comparisonCsv(report), /-1.*"descriptive"/)
})

test('projects hashed feature, ablation, coefficient and strategy diagnostics', () => {
  const { diagnostics } = loadWorkspaceArtifacts(fileURLToPath(new URL('../..', import.meta.url))).experiment
  assert.equal(diagnostics.status, 'available')
  const data = diagnostics.data
  assert.equal(data.ablation.length, 5)
  assert.equal(data.selections.filter(row => row.period === 'historical').length, 19)
  assert.equal(data.exposure.find(row => row.feature === 'gdp_growth' && row.cutoff === '2021-03-31').changed, 21)
  assert.equal(data.protocol.risk_weight.minimum_coverage, .75)
  const first = data.selections.find(row => row.cutoff === '2021-03-31')
  const ridge = first.winners.find(row => row.strategy === 'D2_standard_ridge')
  assert.deepEqual([ridge.lambda, ridge.alpha], [1, 0])
  const riskAware = data.selections.find(row => row.cutoff === '2021-06-30').selected
  assert.deepEqual([riskAware.lambda, riskAware.alpha], [10, 3])
  assert.ok(data.provenance.some(row => row.model === 'C' && row.valueVintage))
  assert.ok(data.coefficients.some(row => row.variant === 'D3_risk_aware_ridge' && row.features.some(feature => feature.weight > 1)))
})
