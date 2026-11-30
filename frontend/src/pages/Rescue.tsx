import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import type { AgentRun, Batch, Donors, Forecast } from '../types'
import { Badge, Button, Card, Empty, errMsg, fmt, Loading, PageHeader, useToast } from '../ui'

function Stat({ k, v, hint }: { k: string; v: string | number; hint?: string }) {
  return <div><dt className="text-xs text-slate-500">{k}</dt><dd className="text-xl font-semibold text-ink">{v}</dd>{hint && <div className="text-[11px] text-slate-400">{hint}</div>}</div>
}

function RunPanel({ run }: { run: AgentRun }) {
  return (
    <Card className="border-teal-200">
      <div className="flex flex-wrap items-center gap-2">
        <div className="font-medium text-ink">Agent run</div>
        <Badge tone={run.mode === 'ai' ? 'teal' : 'amber'}>{run.summary.mode_label}</Badge>
        <Badge>{run.status.replace('_', ' ')}</Badge>
        {run.trigger === 'worker' && <Badge>Started by background worker</Badge>}
      </div>
      {run.summary.fallback_reason && <p className="mt-2 text-xs text-amber-700">{run.summary.fallback_reason}. Finished in rules mode.</p>}
      <ol className="mt-4 space-y-2">
        {run.steps.map(s => (
          <li key={s.n} className="flex gap-3 text-sm">
            <span className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full text-[11px] text-white ${s.ok ? 'bg-brand' : 'bg-rose-500'}`}>{s.n}</span>
            <div><span className="font-mono text-xs text-slate-700">{s.tool}</span>
              <div className="text-xs text-slate-500">{s.ok ? 'Done' : `Rejected: ${String((s.result as { error?: string }).error)}`}</div></div>
          </li>
        ))}
      </ol>
      <div className="mt-4 rounded-xl bg-slate-50 p-3 text-sm">
        <div className="mb-1 font-medium text-slate-700">What the agent actually did</div>
        <ul className="list-disc space-y-0.5 pl-5 text-slate-600">{run.summary.actions.map((a, i) => <li key={i}>{a}</li>)}</ul>
        {run.summary.uncovered_after_search ? <p className="mt-2 font-medium text-amber-800">{run.summary.uncovered_after_search} units were not covered by nearby facilities.</p> : null}
      </div>
      <p className="mt-3 text-xs text-slate-500">{run.summary.approval_note}</p>
      {run.summary.requests_created.length > 0 && <Link to="/transfers" className="mt-3 inline-block text-sm font-medium text-brand underline">Open transfers →</Link>}
    </Card>
  )
}

function Shortage({ f }: { f: Forecast }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [run, setRun] = useState<AgentRun | null>(null)
  const donors = useQuery({ queryKey: ['donors', f.item_id, f.remaining_to_request], enabled: f.remaining_to_request > 0,
    queryFn: () => api<Donors>(`/exchange/donors?item_id=${f.item_id}&quantity=${f.remaining_to_request}`) })
  const go = useMutation({
    mutationFn: () => api<AgentRun>('/agent/runs', { method: 'POST', body: { goal: 'resolve_shortage', item_id: f.item_id } }),
    onSuccess: r => { setRun(r); qc.invalidateQueries(); toast('Agent run finished') },
    onError: e => toast(errMsg(e), 'err'),
  })
  return (
    <div className="space-y-4">
      <Card className={f.warning ? 'border-amber-300' : ''}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="font-medium text-ink">{f.item_name}</div>
          {f.warning ? <Badge tone="amber">Below target cover</Badge> : <Badge tone="green">Cover is fine</Badge>}
        </div>
        {f.status !== 'ok' ? <p className="mt-3 text-sm text-slate-500">{f.status === 'insufficient_data' ? 'Not enough data to forecast (fewer than 14 usable days).' : 'No settings for this item.'}</p> : (
          <>
            <dl className="mt-4 grid grid-cols-2 gap-4 md:grid-cols-4">
              <Stat k="Available" v={f.available} hint={`${f.usable} usable − ${f.reserved} reserved`} />
              <Stat k="Daily forecast" v={f.daily_forecast!.toFixed(1)} hint={`from ${f.records_used} days of dispensing`} />
              <Stat k="Days of cover" v={f.days_of_cover?.toFixed(1) ?? '–'} hint={`target ${f.target_days} (lead ${f.lead_time_days} + safety ${f.safety_days})`} />
              <Stat k="Still to request" v={f.remaining_to_request} hint={`need ${f.need}, in transit ${f.open_inbound}`} />
            </dl>
            <p className="mt-3 text-xs text-slate-500">Need = forecast × {f.target_days} days − available − incoming due before stockout ({f.incoming}).{f.stockout_date ? ` Projected stockout: ${f.stockout_date}.` : ''}{f.incoming_later > 0 ? ` ${f.incoming_later} more is due on or after stockout and is not counted.` : ''}{f.incoming_overdue > 0 ? ` ${f.incoming_overdue} ordered is overdue (not received) and is not counted.` : ''}</p>
            {f.demand_factor !== undefined && f.demand_factor !== 1 && <p className="mt-1 text-xs text-amber-700">Illness outlook (simulated) raised demand × {f.demand_factor.toFixed(2)}: need {f.need} instead of {f.need_without_outlook} without it. <a className="underline" href="/illness">See outlook</a></p>}
            {f.illness_note && <p className="mt-1 text-xs text-slate-500">{f.illness_note}</p>}
          </>
        )}
      </Card>
      {f.remaining_to_request > 0 && (
        <Card>
          <div className="font-medium text-ink">Nearby facilities that can safely help</div>
          {donors.isLoading ? <Loading /> : donors.data && (
            <>
              {donors.data.candidates.length === 0 ? <p className="mt-2 text-sm text-slate-500">No facility can safely spare this item right now.</p> : (
                <ul className="mt-3 divide-y divide-slate-100">
                  {donors.data.candidates.map(c => (
                    <li key={c.facility_id} className="flex items-center justify-between py-2.5 text-sm">
                      <div><div className="font-medium">{c.name}</div><div className="text-xs text-slate-500">{c.distance_km} km (straight line)</div></div>
                      <div className="text-right"><div className="font-semibold">{c.offerable} units</div><div className="text-[11px] text-slate-400">can offer</div></div>
                    </li>
                  ))}
                </ul>
              )}
              <p className="mt-2 text-xs text-slate-500">{donors.data.quantity_note} {donors.data.distance_note} {donors.data.registration_note}</p>
              {donors.data.uncovered > 0 && <p className="mt-2 text-sm font-medium text-amber-800">{donors.data.uncovered} of {f.remaining_to_request} units would stay uncovered.</p>}
            </>
          )}
          <div className="mt-4"><Button onClick={() => go.mutate()} disabled={go.isPending}>{go.isPending ? 'Agent is working…' : 'Ask agent to resolve'}</Button>
            <span className="ml-3 text-xs text-slate-500">The agent can only request. People approve.</span></div>
        </Card>
      )}
      {run && <RunPanel run={run} />}
    </div>
  )
}

function ExpiryRescue() {
  const qc = useQueryClient()
  const toast = useToast()
  const [run, setRun] = useState<AgentRun | null>(null)
  const batches = useQuery({ queryKey: ['batches'], queryFn: () => api<Batch[]>('/inventory/batches') })
  const risky = (batches.data ?? []).filter(b => b.status === 'available' && b.days_to_expiry !== null && b.days_to_expiry > 0 && b.days_to_expiry <= 90)
  const go = useMutation({
    mutationFn: (batch_id: string) => api<AgentRun>('/agent/runs', { method: 'POST', body: { goal: 'rescue_expiry', batch_id } }),
    onSuccess: r => { setRun(r); qc.invalidateQueries(); toast('Agent run finished') }, onError: e => toast(errMsg(e), 'err'),
  })
  return (
    <div className="space-y-4">
      {batches.isLoading ? <Loading /> : risky.length === 0 ? <Empty>No batches are close to expiry.</Empty> : risky.map(b => (
        <Card key={b.id}>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><div className="font-medium text-ink">{b.item_name}</div>
              <div className="text-sm text-slate-500">Batch {b.batch_number} · {b.quantity_on_hand} units ({b.at_risk_units ?? "?"} unlikely to be used in time{b.at_risk_source ? ` · ${b.at_risk_source}` : ''}) · expires {b.expiry_date} ({b.days_to_expiry} days)</div></div>
            <Button variant="secondary" disabled={go.isPending} onClick={() => go.mutate(b.id)}>{go.isPending && go.variables === b.id ? 'Working…' : 'Offer unused stock to a nearby facility'}</Button>
          </div>
          {b.ineligible_reasons.length > 0 && <p className="mt-2 text-xs text-amber-700">Cannot be offered: {b.ineligible_reasons.join(', ')}.</p>}
        </Card>
      ))}
      {run && <RunPanel run={run} />}
    </div>
  )
}

function Drafts() {
  const d = useQuery({ queryKey: ['drafts'], queryFn: () => api<{ id: string; item_name: string; quantity: number; created_via: string; created_at: string; note: string }[]>('/procurement-drafts') })
  if (!d.data?.length) return null
  return (
    <Card>
      <div className="font-medium text-ink">Purchase drafts</div>
      <ul className="mt-2 divide-y divide-slate-100 text-sm">{d.data.map(x => (
        <li key={x.id} className="flex justify-between py-2"><span>{x.item_name} · {x.quantity} units <Badge>{x.created_via === 'agent' ? 'Drafted by agent' : 'Manual'}</Badge></span><span className="text-xs text-slate-500">{fmt(x.created_at)} · {x.note}</span></li>
      ))}</ul>
    </Card>
  )
}

export default function Rescue() {
  const [tab, setTab] = useState<'shortage' | 'expiry'>('shortage')
  const f = useQuery({ queryKey: ['forecasts'], queryFn: () => api<Forecast[]>('/forecasts') })
  const shown = (f.data ?? []).filter(x => x.warning || x.remaining_to_request > 0 || x.open_inbound > 0)
  return (
    <div>
      <PageHeader title="Shortage rescue" subtitle="See the numbers behind each warning, then ask the agent to look for a safe donor." />
      <div className="mb-4 flex w-fit gap-1 rounded-lg bg-slate-200/60 p-1 text-sm">
        {([['shortage', 'Shortages'], ['expiry', 'Expiring stock']] as const).map(([k, l]) => (
          <button key={k} onClick={() => setTab(k)} className={`rounded-md px-3 py-1.5 ${tab === k ? 'bg-white font-medium shadow-sm' : 'text-slate-600'}`}>{l}</button>
        ))}
      </div>
      {tab === 'expiry' ? <ExpiryRescue /> : f.isLoading ? <Loading /> : shown.length === 0
        ? <Empty>No shortage warnings for your facility right now.</Empty>
        : <div className="space-y-8">{shown.map(x => <Shortage key={x.item_id} f={x} />)}</div>}
      <div className="mt-6"><Drafts /></div>
    </div>
  )
}
