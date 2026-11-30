import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type DemoUser } from '../api'
import StockPlan from './StockPlan'
import { Badge, Button, Card, Dialog, Empty, errMsg, Field, fmt, inputCls, label, Loading, PageHeader, useToast } from '../ui'

type Item = { id: string; name: string; category: string }
type Incoming = { id: string; item_id: string; item_name: string; quantity: number; expected_date: string; status: string; timing: 'counted' | 'later' | 'overdue' | null; stockout_date: string | null }
const TIMING = { counted: ['green', 'Counted: due before stockout'], later: ['slate', 'Later: due on/after stockout, not counted'], overdue: ['red', 'Overdue: not received, not counted'] } as const
type Draft = { id: string; item_name: string; quantity: number; status: string; created_via: string; created_at: string; note: string }
const inDays = (n: number) => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10)

function Receive({ order, onClose }: { order: Incoming; onClose: () => void }) {
  const qc = useQueryClient(); const toast = useToast()
  const [f, setF] = useState({ batch_number: '', nafdac_reg_no: '', expiry_date: '', packaging_condition: 'sealed', storage_declaration: '', quantity_received: order.quantity })
  const m = useMutation({ mutationFn: () => api(`/incoming-supplies/${order.id}/receive`, { method: 'POST', body: f }),
    onSuccess: () => { toast('Stock received and added once'); qc.invalidateQueries(); onClose() }, onError: e => toast(errMsg(e), 'err') })
  return (
    <Dialog title="Mark order received" onClose={onClose}>
      <p className="text-sm text-slate-600">{order.item_name} · ordered {order.quantity}. This adds a batch to your stock and removes the order from incoming. It can only be done once.</p>
      <div className="mt-3 space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <Field label="Batch number"><input className={inputCls} value={f.batch_number} onChange={e => setF({ ...f, batch_number: e.target.value })} /></Field>
          <Field label="NAFDAC reg. no."><input className={inputCls} value={f.nafdac_reg_no} onChange={e => setF({ ...f, nafdac_reg_no: e.target.value })} /></Field>
          <Field label="Expiry date"><input type="date" className={inputCls} value={f.expiry_date} onChange={e => setF({ ...f, expiry_date: e.target.value })} /></Field>
          <Field label="Quantity received"><input type="number" min={1} className={inputCls} value={f.quantity_received} onChange={e => setF({ ...f, quantity_received: Number(e.target.value) })} /></Field>
        </div>
        <Field label="Packaging"><select className={inputCls} value={f.packaging_condition} onChange={e => setF({ ...f, packaging_condition: e.target.value })}>{['sealed', 'opened', 'damaged', 'unknown'].map(x => <option key={x}>{x}</option>)}</select></Field>
        <Field label="Storage declaration"><input className={inputCls} value={f.storage_declaration} onChange={e => setF({ ...f, storage_declaration: e.target.value })} /></Field>
      </div>
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button><Button disabled={m.isPending || !f.batch_number || !f.expiry_date || f.quantity_received < 1} onClick={() => m.mutate()}>Add to stock</Button></div>
    </Dialog>
  )
}

export default function Supply() {
  const qc = useQueryClient(); const toast = useToast()
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<DemoUser>('/me') })
  const pharm = me.data?.role === 'pharmacist'
  const items = useQuery({ queryKey: ['items'], queryFn: () => api<Item[]>('/items') })
  const cov = useQuery({ queryKey: ['coverage'], queryFn: () => api<{ label: string; cases_covered: number | null }>('/coverage') })
  const inc = useQuery({ queryKey: ['incoming'], queryFn: () => api<Incoming[]>('/incoming-supplies') })
  const drafts = useQuery({ queryKey: ['drafts'], queryFn: () => api<Draft[]>('/procurement-drafts') })
  const fc = useQuery({ queryKey: ['forecasts'], queryFn: () => api<{ item_id: string }[]>('/forecasts') })
  const setUp = new Set((fc.data ?? []).map(x => x.item_id))
  const [recv, setRecv] = useState<Incoming | null>(null)
  const med = (items.data ?? []).filter(i => i.category === 'medicine' && setUp.has(i.id))
  const [f, setF] = useState({ item_id: '', quantity: 0, expected_date: inDays(5) })
  const itemId = f.item_id || med[0]?.id || ''
  const add = useMutation({ mutationFn: () => api('/incoming-supplies', { method: 'POST', body: { ...f, item_id: itemId } }),
    onSuccess: () => { toast('Incoming supply recorded'); qc.invalidateQueries() }, onError: e => toast(errMsg(e), 'err') })
  const cancel = useMutation({ mutationFn: (id: string) => api(`/incoming-supplies/${id}/cancel`, { method: 'POST' }),
    onSuccess: () => { toast('Cancelled'); qc.invalidateQueries() }, onError: e => toast(errMsg(e), 'err') })
  return (
    <div>
      <PageHeader title="Supply planning" subtitle="Stock coverage, what is already on order, and purchase drafts for needs no donor can cover." />
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="space-y-6">
          <Card>
            <div className="font-medium text-ink">Stock coverage</div>
            {cov.isLoading ? <Loading /> : <>
              <div className="mt-2 text-3xl font-semibold text-ink">{cov.data?.cases_covered ?? '–'} <span className="text-sm font-normal text-slate-500">cases</span></div>
              <p className="mt-1 text-xs text-slate-500">{cov.data?.label}. This shows supply readiness only. It is not a measure of patient capacity.</p></>}
          </Card>
          {pharm ? <Card>
            <div className="font-medium text-ink">Record incoming stock</div>
            <p className="mt-1 text-xs text-slate-500">Stock you have already ordered. An order reduces the shortage need only if it is due before the projected stockout date. Later and overdue orders are shown but not counted. Incoming stock never raises what you can share with others.</p>
            <div className="mt-3 space-y-3">
              <Field label="Item"><select className={inputCls} value={itemId} onChange={e => setF({ ...f, item_id: e.target.value })}>{med.map(i => <option key={i.id} value={i.id}>{i.name}</option>)}</select></Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Quantity"><input type="number" min={1} className={inputCls} value={f.quantity} onChange={e => setF({ ...f, quantity: Number(e.target.value) })} /></Field>
                <Field label="Expected date"><input type="date" className={inputCls} min={inDays(0)} value={f.expected_date} onChange={e => setF({ ...f, expected_date: e.target.value })} /></Field>
              </div>
              <Button disabled={add.isPending || f.quantity < 1 || !itemId} onClick={() => add.mutate()}>Record incoming</Button>
            </div>
          </Card> : <Card><p className="text-sm text-slate-500">Only pharmacists record incoming stock or purchase needs. You can view the list.</p></Card>}
        </div>
        <div className="space-y-6">
          <Card>
            <div className="font-medium text-ink">Incoming stock</div>
            {inc.isLoading ? <Loading /> : !inc.data?.length ? <Empty>Nothing recorded.</Empty> : (
              <ul className="mt-2 divide-y divide-slate-100 text-sm">{inc.data.map(x => (
                <li key={x.id} className="flex items-center justify-between gap-2 py-2">
                  <span>{x.item_name} · {x.quantity} units <span className="text-xs text-slate-500">due {x.expected_date}</span> {x.timing ? <Badge tone={TIMING[x.timing][0]}>{TIMING[x.timing][1]}</Badge> : <Badge>{label(x.status)}</Badge>}</span>
                  {pharm && x.status === 'confirmed' && <span className="flex gap-1"><Button variant="secondary" onClick={() => setRecv(x)}>Mark received</Button><Button variant="ghost" onClick={() => cancel.mutate(x.id)}>Cancel</Button></span>}
                </li>))}</ul>)}
          </Card>
          <Card>
            <div className="font-medium text-ink">Purchase drafts</div>
            <p className="mt-1 text-xs text-slate-500">Created when no donor can cover a need. Drafts are never sent to any supplier. A person places any real order.</p>
            {drafts.isLoading ? <Loading /> : !drafts.data?.length ? <Empty>No drafts.</Empty> : (
              <ul className="mt-2 divide-y divide-slate-100 text-sm">{drafts.data.map(x => (
                <li key={x.id} className="py-2">{x.item_name} · {x.quantity} units <Badge>{x.created_via === 'agent' ? 'Drafted by agent' : 'Manual'}</Badge>
                  <div className="text-xs text-slate-500">{fmt(x.created_at)} · {label(x.status)}</div></li>))}</ul>)}
          </Card>
        </div>
      </div>
      <StockPlan />
      {recv && <Receive order={recv} onClose={() => setRecv(null)} />}
    </div>
  )
}
