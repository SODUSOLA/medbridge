import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type DemoUser } from '../api'
import type { Forecast } from '../types'
import { Badge, Button, Card, errMsg, Field, inputCls, Loading, useToast } from '../ui'

export type Summary = {
  unused_by_batch: Record<string, number>; first_stockout: string | null; unmet_before_next_delivery: number
  stock_at_following_delivery: number; undetermined_batches: Record<string, number>
  monthly: { month: string; demand: number; closing_stock: number; unmet: number; expired: number }[]
  label?: string; new_stock_unused_within_horizon?: number | null
}
export type Scenario = {
  scenario: 'low' | 'expected' | 'high'; multiplier: number; confirmed_only: Summary; with_plan?: Summary
  recommended: { status: string; quantity: number | null; reason: string | null; projection?: Summary }
  order_by_date: string; order_by_urgent?: boolean; action_by_date: string | null; action_by_urgent?: boolean
  early_gap_units: number; surplus_by_batch: Record<string, number>
}
export type Plan = {
  simulated: boolean; banner?: string; fixed_example?: boolean; status?: string; reasons?: string[]
  start: string; next_delivery: string; following_delivery: string; new_stock_expiry: string; safety_units: number
  batches: { id: string; label: string; expiry: string | null; quantity: number }[]
  scenarios: Scenario[]; max_early_surplus: number; assumptions: string[]
  supplier_name?: string | null; supplier_lead_days?: number; method_notes?: string[]
}

const NAME = { low: 'Low (×0.8)', expected: 'Expected', high: 'High (×1.2)' }

function Action({ tone, big, text }: { tone: string; big: string; text: string }) {
  return <div className={`rounded-xl p-3 ${tone}`}><div className="text-xl font-semibold">{big}</div><div className="text-xs text-slate-700">{text}</div></div>
}

export function PlanView({ p }: { p: Plan }) {
  const exp = p.scenarios.find(s => s.scenario === 'expected')!
  const high = p.scenarios.find(s => s.scenario === 'high')!
  const unusedTotal = Object.values(exp.confirmed_only.unused_by_batch).reduce((a, b) => a + b, 0)
  const so = exp.confirmed_only.first_stockout
  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-4">
        <Action tone="bg-rose-50" big={`${unusedTotal}`} text="units may expire unused (expected, without a new delivery)" />
        <Action tone="bg-amber-50" big={so ?? 'No stockout'} text={so ? 'stock may run out on this date if nothing new arrives' : 'no stockout projected before the next delivery'} />
        <Action tone="bg-sky-50" big={exp.recommended.quantity === null ? 'Not possible' : `${exp.recommended.quantity}`}
          text={exp.recommended.quantity === null ? (exp.recommended.reason ?? '') : `order by ${exp.order_by_date}${exp.order_by_urgent ? ' (urgent: date has passed or is today)' : ''}`} />
        <Action tone="bg-emerald-50" big={`${p.max_early_surplus}`} text="units that may be offered early (high scenario, before other transfer checks)" />
      </div>
      {exp.early_gap_units > 0 && <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">Early gap: about {exp.early_gap_units} units of demand are unmet before the next delivery{exp.action_by_date ? `; act by ${exp.action_by_date}` : ''}. An order arriving at the next delivery cannot fix this. It needs a transfer or an earlier order, decided by a pharmacist.</p>}
      <Card>
        <div className="mb-2 font-medium text-ink">Low, expected and high demand</div>
        <div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr className="text-left text-xs text-slate-500"><th className="py-1">Scenario</th>
          {p.batches.map(b => <th key={b.id}>Unused {b.label}</th>)}<th>First stockout (no new delivery)</th><th>Unmet before next delivery</th><th>Order at next delivery</th></tr></thead>
          <tbody>{p.scenarios.map(s => (
            <tr key={s.scenario} className={`border-t border-slate-100 ${s.scenario === 'expected' ? 'bg-teal-50 font-medium' : ''}`}><td className="py-1.5">{NAME[s.scenario]}</td>
              {p.batches.map(b => <td key={b.id}>{s.confirmed_only.unused_by_batch[b.id] ?? 0}</td>)}
              <td>{s.confirmed_only.first_stockout ?? '–'}</td><td>{s.confirmed_only.unmet_before_next_delivery}</td>
              <td>{s.recommended.quantity ?? 'Not possible'}</td></tr>))}</tbody></table></div>
        <p className="mt-2 text-xs text-slate-500">Low and high are expected demand ×0.8 and ×1.2. This 20% is a demo assumption, not a confidence interval or a maximum possible demand.</p>
      </Card>
      {exp.with_plan && (
        <Card><div className="font-medium text-ink">With and without the planned delivery</div>
          <p className="mt-1 text-sm text-slate-600">Confirmed only: {exp.confirmed_only.stock_at_following_delivery} usable at the following delivery. With the unconfirmed planned delivery: {exp.with_plan.stock_at_following_delivery}.</p></Card>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <div className="mb-2 font-medium text-ink">Batches</div>
          <table className="w-full text-sm"><thead><tr className="text-left text-xs text-slate-500"><th className="py-1">Batch</th><th>Expiry</th><th>Quantity</th><th>Expected unused</th><th>Early surplus (high)</th></tr></thead>
            <tbody>{p.batches.map(b => <tr key={b.id} className="border-t border-slate-100"><td className="py-1.5">{b.label}</td><td>{b.expiry ?? 'unknown'}</td><td>{b.quantity}</td>
              <td>{exp.confirmed_only.unused_by_batch[b.id] ?? (exp.confirmed_only.undetermined_batches[b.id] !== undefined ? 'not determined' : 0)}</td><td>{high.surplus_by_batch[b.id] ?? 'none'}</td></tr>)}</tbody></table>
          <p className="mt-2 text-xs text-slate-500">Next delivery {p.next_delivery}, following delivery {p.following_delivery}. New stock assumed to expire {p.new_stock_expiry}. Safety stock {p.safety_units} units.{p.supplier_name ? ` Supplier: ${p.supplier_name}, lead time ${p.supplier_lead_days} days.` : ''}</p>
        </Card>
        <Card>
          <div className="mb-2 font-medium text-ink">Month by month (expected)</div>
          <div className="max-h-72 overflow-auto"><table className="w-full text-sm"><thead><tr className="text-left text-xs text-slate-500"><th className="py-1">Month</th><th>Demand</th><th>Closing stock</th><th>Unmet</th><th>Expired</th></tr></thead>
            <tbody>{exp.confirmed_only.monthly.map(m => <tr key={m.month} className="border-t border-slate-100"><td className="py-1">{m.month}</td><td>{m.demand}</td><td>{m.closing_stock}</td><td>{m.unmet || '–'}</td><td>{m.expired || '–'}</td></tr>)}</tbody></table></div>
          <p className="mt-2 text-xs text-slate-500">Without any new delivery. Stockout and expiry months show where stock runs out or leaves.</p>
        </Card>
      </div>
      <Card>
        <div className="mb-1 font-medium text-ink">How this was calculated</div>
        <ul className="list-disc space-y-1 pl-5 text-xs text-slate-600">{p.assumptions.map(a => <li key={a}>{a}</li>)}
          {(p.method_notes ?? []).map(a => <li key={a}>{a}</li>)}</ul>
        <p className="mt-2 text-xs text-slate-500">Estimate from simulated data. Longer forecasts are less certain. This is a projection: it never creates a transfer, an order or a stock movement.</p>
      </Card>
    </div>
  )
}

type Live = Plan & { item_id?: string; item_name?: string; schedule: Sched | null; schedule_outdated?: boolean
  projection_only?: { until: string; first_stockout: string | null }; reasons?: string[] }
type Sched = { next_delivery_date: string; following_delivery_date: string; supplier_name: string | null; supplier_lead_days: number; assumed_shelf_life_days: number; planned_quantity: number | null }

function ScheduleForm({ itemId, s, canEdit }: { itemId: string; s: Sched | null; canEdit: boolean }) {
  const qc = useQueryClient(); const toast = useToast()
  const [f, setF] = useState<Sched>(s ?? { next_delivery_date: '', following_delivery_date: '', supplier_name: '', supplier_lead_days: 14, assumed_shelf_life_days: 540, planned_quantity: null })
  const m = useMutation({ mutationFn: () => api(`/stock-plan/${itemId}/schedule`, { method: 'PUT', body: { ...f, planned_quantity: f.planned_quantity || null } }),
    onSuccess: () => { toast('Schedule saved'); qc.invalidateQueries({ queryKey: ['stock-plan'] }) }, onError: e => toast(errMsg(e), 'err') })
  if (!canEdit) return <p className="text-sm text-slate-500">Only a pharmacist can edit the restock schedule.</p>
  return (
    <div className="grid gap-3 md:grid-cols-3">
      <Field label="Next delivery"><input type="date" className={inputCls} value={f.next_delivery_date} onChange={e => setF({ ...f, next_delivery_date: e.target.value })} /></Field>
      <Field label="Following delivery"><input type="date" className={inputCls} value={f.following_delivery_date} onChange={e => setF({ ...f, following_delivery_date: e.target.value })} /></Field>
      <Field label="Supplier name"><input className={inputCls} value={f.supplier_name ?? ''} onChange={e => setF({ ...f, supplier_name: e.target.value })} /></Field>
      <Field label="Supplier lead time (days)"><input type="number" min={0} className={inputCls} value={f.supplier_lead_days} onChange={e => setF({ ...f, supplier_lead_days: Number(e.target.value) })} /></Field>
      <Field label="Assumed shelf life of new stock (days)"><input type="number" min={1} className={inputCls} value={f.assumed_shelf_life_days} onChange={e => setF({ ...f, assumed_shelf_life_days: Number(e.target.value) })} /></Field>
      <Field label="Planned quantity (optional, unconfirmed)"><input type="number" min={0} className={inputCls} value={f.planned_quantity ?? ''} onChange={e => setF({ ...f, planned_quantity: e.target.value === '' ? null : Number(e.target.value) })} /></Field>
      <div className="md:col-span-3"><Button disabled={m.isPending || !f.next_delivery_date || !f.following_delivery_date} onClick={() => m.mutate()}>Save schedule</Button>
        <span className="ml-3 text-xs text-slate-500">A scheduled delivery is not confirmed stock. Record confirmed orders under Incoming stock.</span></div>
    </div>
  )
}

function Hospital() {
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<DemoUser>('/me') })
  const items = useQuery({ queryKey: ['forecasts'], queryFn: () => api<Forecast[]>('/forecasts') })
  const [sel, setSel] = useState('')
  const itemId = sel || items.data?.[0]?.item_id || ''
  const q = useQuery({ queryKey: ['stock-plan', itemId], queryFn: () => api<Live>(`/stock-plan/${itemId}`), enabled: !!itemId })
  if (items.isLoading) return <Loading />
  return (
    <div className="space-y-3">
      <Field label="Item"><select className={inputCls} value={itemId} onChange={e => setSel(e.target.value)}>{items.data?.map(i => <option key={i.item_id} value={i.item_id}>{i.item_name}</option>)}</select></Field>
      {q.isLoading ? <Loading /> : q.data && (
        <>
          {q.data.status === 'cannot_estimate' && <p className="rounded-lg bg-slate-100 px-3 py-2 text-sm text-slate-700"><b>Cannot estimate.</b> {q.data.reasons?.join(' ')}</p>}
          {q.data.status === 'not_feasible' && <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900"><b>No safe single-delivery order.</b> {[...new Set(q.data.reasons ?? [])].join(' ')}</p>}
          {q.data.projection_only && <p className="rounded-lg bg-slate-100 px-3 py-2 text-sm text-slate-700">Projection shown only up to {q.data.projection_only.until}{q.data.projection_only.first_stockout ? `; first stockout ${q.data.projection_only.first_stockout}` : ''}.</p>}
          {q.data.scenarios?.length > 0 && <PlanView p={q.data} />}
          <Card><div className="mb-2 font-medium text-ink">Restock schedule{q.data.item_name ? ` · ${q.data.item_name}` : ''}</div>
            <ScheduleForm key={itemId + JSON.stringify(q.data.schedule)} itemId={itemId} s={q.data.schedule} canEdit={me.data?.role === 'pharmacist'} /></Card>
        </>)}
    </div>
  )
}

export default function StockPlan() {
  const [tab, setTab] = useState<'example' | 'hospital'>('hospital')
  const ex = useQuery({ queryKey: ['stock-plan-example'], queryFn: () => api<Plan>('/stock-plan/example') })
  return (
    <div className="mt-8">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div><h2 className="text-lg font-semibold text-ink">Stock plan</h2>
          <p className="text-sm text-slate-500">Expected expiry, shortages and order size across a restock cycle.</p></div>
        <Badge tone="amber">Simulated · with a restock schedule it limits expiry warnings, rescue surplus and donor sharing</Badge>
      </div>
      <div className="mb-3 flex gap-1 rounded-lg bg-slate-100 p-1 text-sm w-fit">
        {(['hospital', 'example'] as const).map(k => <button key={k} onClick={() => setTab(k)} className={`rounded-md px-4 py-1.5 ${tab === k ? 'bg-white font-medium shadow-sm' : 'text-slate-600'}`}>{k === 'example' ? 'Example scenario' : 'This hospital'}</button>)}
      </div>
      {tab === 'hospital' && <><p className="mb-2 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">Live simulated data for your hospital. Estimate only.</p><Hospital /></>}
      {tab === 'example' && (ex.isLoading ? <Loading /> : ex.data && (
        <div className="space-y-3">
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm font-medium text-amber-900">{ex.data.banner} · invented numbers dated 2027.</p>
          <PlanView p={ex.data} />
        </div>))}
    </div>
  )
}
