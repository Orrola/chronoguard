import { useEffect, useRef } from 'react'
import { init, use as registerCharts } from 'echarts/core'
import type { EChartsCoreOption } from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { Cohort, MetricKey } from '../api/contracts'
import { metrics, models, quarterLabel } from './research'

registerCharts([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])
const labelStyle = { color: '#53657a', fontSize: 12, fontFamily: 'Inter Variable, system-ui, sans-serif' }
const lineColor = '#dce3eb'

function Chart({ option, label, className = '' }: { option: EChartsCoreOption; label: string; className?: string }) {
  const host = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const element = host.current
    if (!element) return
    const chart = init(element, undefined, { renderer: 'canvas' })
    chart.setOption(option)
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(element)
    return () => { observer.disconnect(); chart.dispose() }
  }, [option])
  return <div ref={host} className={`research-chart ${className}`} role="img" aria-label={label} />
}

export function PerformanceChart({ cohort, metric }: { cohort: Cohort; metric: MetricKey }) {
  const config = metrics[metric]
  const values = cohort.models.map(model => model.metrics[metric])
  const finite = values.filter((value): value is number => value !== null)
  const maximum = Math.max(0, ...finite)
  const minimum = Math.min(0, ...finite)
  const padding = Math.max(maximum - minimum, .1) * .14
  const options: EChartsCoreOption = {
    animation: false, grid: { top: 14, left: 92, right: 62, bottom: 41 },
    tooltip: { trigger: 'item', confine: true, valueFormatter: (value: number) => `${value.toFixed(6)} ${config.unit}` },
    xAxis: {
      type: 'value', min: minimum < 0 ? minimum - padding : 0, max: maximum + padding,
      axisLabel: labelStyle, axisLine: { lineStyle: { color: lineColor } },
      name: config.unit, nameLocation: 'middle', nameGap: 26, nameTextStyle: labelStyle,
      splitLine: { lineStyle: { color: '#edf1f5' } },
    },
    yAxis: { type: 'category', inverse: true, data: cohort.models.map(model => `Model ${model.id}`),
      axisLabel: { ...labelStyle, margin: 12 }, axisLine: { lineStyle: { color: lineColor } }, axisTick: { show: false } },
    series: [{ type: 'bar', name: config.label, barMaxWidth: 30,
      data: cohort.models.map(({ id }, index) => ({ value: values[index], itemStyle: {
        color: models[id].color, borderRadius: values[index] !== null && values[index] < 0 ? [4, 0, 0, 4] : [0, 4, 4, 0],
      } })),
      label: { show: true, position: 'outside', color: '#102438', fontFamily: 'IBM Plex Mono, monospace', fontSize: 11,
        formatter: (item: { value: number | null }) => item.value === null ? '' : item.value.toFixed(3) },
    }],
  }
  return <Chart option={options} label={`${config.label} in ${config.unit}. Exact values follow in the model metrics table.`} />
}

export function ForecastChart({ cohort, errors = false }: { cohort: Cohort; errors?: boolean }) {
  const actual = { name: 'Actual yield', type: 'line', data: cohort.quarters.map(row => row.actual),
    itemStyle: { color: '#172a40' }, symbolSize: 6, lineStyle: { width: 2, type: 'dashed' } }
  const option: EChartsCoreOption = {
    animation: false,
    tooltip: { trigger: 'axis', confine: true, valueFormatter: (value: number | null) => value === null ? 'Unavailable' : value.toFixed(4) },
    legend: { top: 4, type: 'scroll', textStyle: labelStyle },
    grid: { top: 55, bottom: 42, left: 63, right: 22 },
    xAxis: { type: 'category', data: cohort.quarters.map(row => quarterLabel(row.targetStart)),
      axisLabel: { ...labelStyle, hideOverlap: true }, name: 'Forecast target quarter', nameLocation: 'middle', nameGap: 29, nameTextStyle: labelStyle },
    yAxis: { type: 'value', scale: !errors, name: errors ? 'Percentage points' : 'Yield (%)', nameTextStyle: labelStyle,
      axisLabel: labelStyle, splitLine: { lineStyle: { color: '#edf1f5' } } },
    series: [...(errors ? [] : [actual]), ...cohort.models.map(({ id }) => ({
      name: `Model ${id}`, type: 'line', connectNulls: false, symbolSize: 5, itemStyle: { color: models[id].color },
      data: cohort.quarters.map(row => {
        const value = row.predictions[id]
        if (value === undefined) return null
        return errors && row.actual !== null ? value - row.actual : value
      }),
    }))],
  }
  return <Chart option={option} className="research-chart--forecast"
    label={`${errors ? 'Forecast errors in percentage points' : 'Treasury yield in percent'} by forecast target quarter. Exact values follow in the forecast table.`} />
}

export function ObservationChart({ results }: { results: import('../api/contracts').ObservationsResult[] }) {
  const valid = results.filter(result => result.observations.length)
  const dates = [...new Set(valid.flatMap(result => result.observations.map(row => row.observation_date)))].sort()
  const units = [...new Set(valid.map(result => result.units).filter(Boolean))]
  if (units.length !== 1) return <p className="field-note">Series definitions differ across vintages. Each table retains its own units.</p>
  const option: EChartsCoreOption = {
    animation: false,
    grid: { top: 53, bottom: 62, left: 49, right: 15 },
    legend: { type: 'scroll', top: 0, textStyle: { ...labelStyle, fontSize: 10 } },
    tooltip: { trigger: 'axis', confine: true, valueFormatter: (item: number | null) => item === null ? 'Unavailable' : String(item) },
    xAxis: { type: 'category', data: dates, name: 'Observation date', nameLocation: 'middle', nameGap: 39,
      axisLabel: { ...labelStyle, fontSize: 9, hideOverlap: true, rotate: 35 } },
    yAxis: { type: 'value', scale: true, axisLabel: { ...labelStyle, fontSize: 9 } },
    series: valid.map((result, index) => {
      const values = new Map(result.observations.map(row => [row.observation_date,
        row.value !== null && Number.isFinite(Number(row.value)) ? Number(row.value) : null]))
      return { name: result.requested_as_of ? 'As of ' + result.requested_as_of : 'Latest', type: 'line',
        connectNulls: false, symbolSize: 7, itemStyle: { color: index ? models.D.color : models.C.color },
        data: dates.map(date => values.get(date) ?? null) }
    }),
  }
  return <div><p className="field-note">Observation values · {units[0]}</p><Chart option={option} label={`Native-frequency observation history in ${units[0]}. Data tables follow.`} /></div>
}
