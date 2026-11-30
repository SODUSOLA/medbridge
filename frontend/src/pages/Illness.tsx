import { useQuery } from '@tanstack/react-query'
import { Area, Bar, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api } from '../api'
import { Badge, Card, Loading, PageHeader, label } from '../ui'

type Pred = { h: number; week_start: string; forecast: number; low: number | null; high: number | null; mae: number | null }
type Outlook = {
  facility: string; enabled: boolean; run_id: string; as_of_week: string; method: string; history_weeks: number; limited_history: boolean
  predictions: Pred[]; highest_week: string; recent_cases: number | null; near_cases: number | null; raw_factor: number | null
  demand_factor: number; factor_capped: boolean; limits: number[]; range_label: string
  backtest: { mae?: Record<string, Record<string, number | null>>; method_avg_mae_h1_h2?: Record<string, number>; why?: string; optimistic_note?: string; chosen?: string }
  pattern: { week_of_year: number; avg_cases: number }[]; history: { week_start: string; cases: number | null; rainfall_mm: number | null }[]
  supplies: { item_id: string; item_name: string; set_by: string; base_daily: number | null; demand_factor: number; need_without_outlook: number; need_with_outlook: number; note: string
    weekly: { h: number; week_start: string; factor: number; expected_weekly_demand: number | null }[] }[]
  label: string; assumption: string; future_work: string
}
const METHOD_TEXT: Record<string, string> = { weather_model: 'Weather model', seasonal_baseline: 'Seasonal baseline', recent_average: 'Recent average', insufficient_data: 'Insufficient data' }
const short = (d: string) => d.slice(5)

export default function Illness() {
  const q = useQuery({ queryKey: ['illness'], queryFn: () => api<Outlook>('/illness/outlook') })
  if (q.isLoading) return <Loading />
  if (q.isError || !q.data) return <p className="text-sm text-slate-500">The illness outlook is available to staff of a facility.</p>
  const o = q.data
  const fc = o.predictions.map(p => ({ week: short(p.week_start), forecast: p.forecast, range: p.low !== null && p.high !== null ? [p.low, p.high] : undefined }))
  const mae = o.backtest.mae
  return (
    <div className="space-y-6">
      <PageHeader title="Illness outlook" subtitle={`${o.facility} · malaria, weekly counts · as of week starting ${o.as_of_week}`} right={<Badge tone="amber">Simulated data</Badge>} />
      <p className="-mt-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">{o.label}</p>
      {!o.enabled && <p className="rounded-lg bg-slate-100 px-3 py-2 text-sm text-slate-600">The illness adjustment is switched off. Factor 1 is used in every calculation.</p>}

      <div className="grid gap-4 md:grid-cols-4">
        <Card><div className="text-xs text-slate-500">Method used</div><div className="mt-1 text-lg font-semibold text-ink">{METHOD_TEXT[o.method]}</div>{o.limited_history && <Badge tone="amber">Limited history</Badge>}<div className="mt-1 text-xs text-slate-500">{o.history_weeks} complete weeks</div></Card>
        <Card><div className="text-xs text-slate-500">Highest forecast week</div><div className="mt-1 text-lg font-semibold text-ink">{o.highest_week}</div></Card>
        <Card><div className="text-xs text-slate-500">Demand factor</div><div className="mt-1 text-lg font-semibold text-ink">× {o.demand_factor.toFixed(2)}</div>
          <div className="text-xs text-slate-500">{o.factor_capped ? `Limited to ${o.limits[0]}–${o.limits[1]}` : `Limits ${o.limits[0]}–${o.limits[1]} (demo defaults)`}</div></Card>
        <Card><div className="text-xs text-slate-500">Recent vs near-term cases</div><div className="mt-1 text-lg font-semibold text-ink">{o.recent_cases?.toFixed(0) ?? '–'} → {o.near_cases?.toFixed(0) ?? '–'}</div><div className="text-xs text-slate-500">per week (last 4 weeks vs next 2)</div></Card>
      </div>

      <Card>
        <div className="mb-1 font-medium text-ink">Next 4 weeks: forecast cases</div>
        <p className="mb-3 text-xs text-slate-500">{o.range_label}</p>
        <div className="h-64"><ResponsiveContainer><ComposedChart data={fc}>
          <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" /><XAxis dataKey="week" /><YAxis /><Tooltip /><Legend />
          <Area dataKey="range" name="Rough range" stroke="none" fill="#99f6e4" fillOpacity={0.6} />
          <Line dataKey="forecast" name="Forecast" stroke="#0f766e" strokeWidth={2} dot />
        </ComposedChart></ResponsiveContainer></div>
      </Card>

      <Card>
        <div className="mb-3 font-medium text-ink">Weekly cases and rainfall (last 52 weeks)</div>
        <div className="h-64"><ResponsiveContainer><ComposedChart data={o.history.map(h => ({ ...h, week: short(h.week_start) }))}>
          <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" /><XAxis dataKey="week" interval={7} /><YAxis yAxisId="l" /><YAxis yAxisId="r" orientation="right" /><Tooltip /><Legend />
          <Bar yAxisId="r" dataKey="rainfall_mm" name="Rainfall (mm)" fill="#bae6fd" />
          <Line yAxisId="l" dataKey="cases" name="Cases" stroke="#0f766e" dot={false} strokeWidth={2} />
        </ComposedChart></ResponsiveContainer></div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <div className="mb-3 font-medium text-ink">Usual pattern across the year</div>
          <div className="h-56"><ResponsiveContainer><ComposedChart data={o.pattern}>
            <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" /><XAxis dataKey="week_of_year" interval={5} /><YAxis /><Tooltip />
            <Line dataKey="avg_cases" name="Average cases" stroke="#475569" dot={false} strokeWidth={2} />
          </ComposedChart></ResponsiveContainer></div>
          <p className="mt-2 text-xs text-slate-500">Average by week of year from the simulated history.</p>
        </Card>
        <Card>
          <div className="mb-2 font-medium text-ink">How accurate was each method? (error in cases per week)</div>
          {mae ? (
            <table className="w-full text-sm"><thead><tr className="text-left text-xs text-slate-500"><th className="py-1">Method</th>{[1, 2, 3, 4].map(h => <th key={h}>h={h}</th>)}</tr></thead>
              <tbody>{Object.keys(mae).map(m => (
                <tr key={m} className={m === o.backtest.chosen ? 'bg-teal-50 font-medium' : ''}><td className="py-1">{METHOD_TEXT[m]}{m === o.backtest.chosen && ' ✓'}</td>
                  {[1, 2, 3, 4].map(h => <td key={h}>{mae[m][String(h)]?.toFixed(1) ?? '–'}</td>)}</tr>))}</tbody></table>
          ) : <p className="text-sm text-slate-500">With under 104 complete weeks only a simple baseline is used, so no comparison is shown.</p>}
          {o.backtest.why && <p className="mt-2 text-xs text-slate-600">{o.backtest.why}</p>}
          {o.backtest.optimistic_note && <p className="mt-1 text-xs text-amber-700">{o.backtest.optimistic_note}</p>}
          <p className="mt-1 text-xs text-slate-500">Rolling test over the last 26 weeks, in time order. Weaker later horizons are visible above.</p>
        </Card>
      </div>

      {o.supplies.map(s => (
        <Card key={s.item_id}>
          <div className="flex flex-wrap items-center justify-between gap-2"><div className="font-medium text-ink">{s.item_name}</div><Badge>{`Mapped to malaria · ${s.set_by}`}</Badge></div>
          <div className="mt-4 grid gap-4 md:grid-cols-3">
            <div><div className="text-xs text-slate-500">Shortage need without outlook</div><div className="text-2xl font-semibold">{s.need_without_outlook}</div></div>
            <div><div className="text-xs text-slate-500">Shortage need with outlook</div><div className="text-2xl font-semibold text-amber-700">{s.need_with_outlook}</div></div>
            <div><div className="text-xs text-slate-500">Demand factor applied</div><div className="text-2xl font-semibold">× {s.demand_factor.toFixed(2)}</div></div>
          </div>
          <table className="mt-4 w-full text-sm"><thead><tr className="text-left text-xs text-slate-500"><th className="py-1">Week starting</th><th>Weekly factor</th><th>Estimated demand (units)</th></tr></thead>
            <tbody>{s.weekly.map(w => <tr key={w.h} className="border-t border-slate-100"><td className="py-1.5">{w.week_start}</td><td>× {w.factor.toFixed(2)}</td><td>{w.expected_weekly_demand ?? '–'}</td></tr>)}</tbody></table>
          <p className="mt-3 text-xs text-slate-500">{s.note}</p>
        </Card>
      ))}
      <p className="text-xs text-slate-500">{o.assumption} {o.future_work} Illness data shown is only your facility's. The outlook alone never creates a request; only a calculated shortage can.</p>
      <p className="text-xs text-slate-400">{label('forecast run')} {o.run_id}</p>
    </div>
  )
}
