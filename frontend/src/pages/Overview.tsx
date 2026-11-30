import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api, downloadReport, type DemoUser } from '../api'
import type { Batch, Forecast, Transfer } from '../types'
import { Badge, Button, Card, Empty, errMsg, label, Loading, PageHeader, useToast } from '../ui'

const TODO = ['donor_approve', 'accept', 'mark_preparing', 'mark_ready', 'dispatch', 'mark_arrived', 'receive']
const TODO_TEXT: Record<string, string> = { donor_approve: 'Approve request', accept: 'Accept offer', mark_preparing: 'Start preparing', mark_ready: 'Mark ready', dispatch: 'Dispatch', mark_arrived: 'Record arrival', receive: 'Confirm receipt' }

export default function Overview() {
  const toast = useToast()
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<DemoUser>('/me') })
  const pharm = me.data?.role === 'pharmacist'
  const f = useQuery({ queryKey: ['forecasts'], queryFn: () => api<Forecast[]>('/forecasts'), enabled: !!me.data?.facility_id })
  const t = useQuery({ queryKey: ['transfers'], queryFn: () => api<Transfer[]>('/transfers'), refetchInterval: 5000, enabled: !!me.data?.facility_id })
  const b = useQuery({ queryKey: ['batches'], queryFn: () => api<Batch[]>('/inventory/batches'), enabled: !!me.data?.facility_id })
  const pending = (t.data ?? []).filter(x => x.next_actions.some(a => TODO.includes(a)))
  const expiring = (b.data ?? []).filter(x => x.status === 'available' && x.days_to_expiry !== null && x.days_to_expiry > 0 && x.at_risk_units !== null && x.at_risk_units > 0)
  const atRiskTotal = expiring.reduce((n, x) => n + (x.at_risk_units ?? 0), 0)
  const received = (t.data ?? []).filter(x => x.status === 'received')
  const unitsIn = received.filter(x => x.my_side === 'receiver').reduce((n, x) => n + x.quantity, 0)
  const unitsOut = received.filter(x => x.my_side === 'donor').reduce((n, x) => n + x.quantity, 0)
  const rescued = received.filter(x => x.kind === 'expiry_rescue' && x.my_side === 'donor').reduce((n, x) => n + x.quantity, 0)
  const warnings = (f.data ?? []).filter(x => x.warning)
  const drafts = useQuery({ queryKey: ['drafts'], queryFn: () => api<{ id: string; status: string }[]>('/procurement-drafts'), enabled: !!me.data?.facility_id, refetchInterval: 5000 })
  const openDrafts = (drafts.data ?? []).filter(d => d.status === 'draft').length
  return (
    <div>
      <PageHeader title="Overview" subtitle={`${me.data?.facility_name ?? ''} · what needs attention today`}
        right={me.data?.facility_id && <Button variant="secondary" onClick={() => downloadReport().then(() => toast('Report downloaded (simulated data)')).catch(e => toast(errMsg(e), 'err'))}>Download report (CSV)</Button>} />
      {(f.isLoading || t.isLoading) && <Loading />}
      {me.data?.facility_id && (
        <div className="mb-6 grid gap-4 md:grid-cols-2">
          <Card>
            <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Needs attention</div>
            <div className="mt-2 grid grid-cols-4 gap-2 text-center">
              <Link to="/rescue" className="rounded-lg bg-amber-50 p-3"><div className="text-2xl font-semibold text-amber-800">{warnings.length}</div><div className="text-xs text-slate-600">shortage warnings</div></Link>
              <Link to="/transfers" className="rounded-lg bg-sky-50 p-3"><div className="text-2xl font-semibold text-sky-800">{pending.length}</div><div className="text-xs text-slate-600">waiting for you</div></Link>
              <Link to="/rescue" className="rounded-lg bg-rose-50 p-3"><div className="text-2xl font-semibold text-rose-800">{atRiskTotal}</div><div className="text-xs text-slate-600">units unlikely to be used before expiry</div></Link>
              <Link to="/supply" className="rounded-lg bg-violet-50 p-3"><div className="text-2xl font-semibold text-violet-800">{openDrafts}</div><div className="text-xs text-slate-600">purchase drafts to review</div></Link>
            </div>
          </Card>
          <Card>
            <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">Results so far (simulated data)</div>
            <div className="mt-2 grid grid-cols-3 gap-3 text-center">
              <div className="rounded-lg bg-slate-50 p-3"><div className="text-2xl font-semibold">{unitsIn}</div><div className="text-xs text-slate-600">units received from other facilities</div></div>
              <div className="rounded-lg bg-slate-50 p-3"><div className="text-2xl font-semibold">{unitsOut}</div><div className="text-xs text-slate-600">units sent to other facilities</div></div>
              <div className="rounded-lg bg-slate-50 p-3"><div className="text-2xl font-semibold">{rescued}</div><div className="text-xs text-slate-600">near-expiry units moved to a taker</div></div>
            </div>
            <p className="mt-2 text-xs text-slate-500">Counts of completed transfers in this demo. Not a measure of accuracy or health impact.</p>
          </Card>
        </div>
      )}
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Stock and days of cover</h2>
          {f.data?.length === 0 && <Empty>No forecasts for this role.</Empty>}
          <div className="grid gap-4 md:grid-cols-2">
            {f.data?.map(x => (
              <Card key={x.item_id} className={x.warning ? 'border-amber-300' : ''}>
                <div className="flex items-start justify-between gap-3"><div className="font-medium text-ink">{x.item_name}</div>
                  {x.warning ? <Badge tone="amber">Shortage risk</Badge> : x.status === 'insufficient_data' ? <Badge>Not enough data</Badge> : <Badge tone="green">OK</Badge>}</div>
                <dl className="mt-4 grid grid-cols-3 gap-3 text-sm">
                  <div><dt className="text-slate-500">Available</dt><dd className="text-xl font-semibold">{x.available}</dd></div>
                  <div><dt className="text-slate-500">Days of cover</dt><dd className="text-xl font-semibold">{x.days_of_cover?.toFixed(1) ?? '–'}</dd></div>
                  <div><dt className="text-slate-500">Still needed</dt><dd className="text-xl font-semibold">{x.remaining_to_request}</dd></div>
                </dl>
                {x.target_days && <p className="mt-2 text-xs text-slate-500">Target: {x.target_days} days (resupply {x.lead_time_days} + safety {x.safety_days})</p>}
              </Card>
            ))}
          </div>
          {warnings.length > 0 && pharm && <Link to="/rescue" className="inline-block rounded-lg bg-brand px-4 py-2 text-sm font-medium text-white hover:bg-brand-dark">Resolve {warnings.length} shortage warning{warnings.length > 1 ? 's' : ''} →</Link>}
        </div>
        <div className="space-y-6">
          <div>
            <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-500">Waiting for you</h2>
            {pending.length === 0 ? <Empty>Nothing waiting.</Empty> : (
              <Card className="divide-y divide-slate-100 !p-0">{pending.map(x => (
                <Link to="/transfers" key={x.id} className="block px-4 py-3 hover:bg-slate-50">
                  <div className="text-sm font-medium text-ink">{x.item_name} · {x.quantity}</div>
                  <div className="text-xs text-slate-500">{label(x.status)} · {x.next_actions.filter(a => TODO.includes(a)).map(a => TODO_TEXT[a]).join(', ')}</div>
                </Link>))}</Card>
            )}
          </div>
          <div>
            <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-500">Stock unlikely to be used before expiry</h2>
            {expiring.length === 0 ? <Empty>No batches close to expiry.</Empty> : (
              <Card className="divide-y divide-slate-100 !p-0">{expiring.map(x => (
                <div key={x.id} className="px-4 py-3 text-sm"><div className="font-medium text-ink">{x.item_name}</div>
                  <div className="text-xs text-slate-500">{x.at_risk_units} of {x.quantity_on_hand} units unlikely to be used · {x.days_to_expiry} days left{x.at_risk_source ? ` · ${x.at_risk_source}` : ''}</div></div>))}</Card>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
