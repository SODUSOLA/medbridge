import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import type { Batch } from '../types'
import { Badge, Button, Card, Dialog, errMsg, Field, inputCls, label, Loading, PageHeader, STATUS_TONE, useToast } from '../ui'

type Item = { id: string; name: string; category: string }
const yesterday = () => new Date(Date.now() - 86400000).toISOString().slice(0, 10)

function Dispensing({ items, onClose }: { items: Item[]; onClose: () => void }) {
  const qc = useQueryClient(); const toast = useToast()
  const [f, setF] = useState({ item_id: items[0]?.id ?? '', record_date: yesterday(), quantity: 0, stocked_out: false })
  const m = useMutation({ mutationFn: () => api('/inventory/dispensing', { method: 'POST', body: f }),
    onSuccess: () => { toast('Dispensing record added'); qc.invalidateQueries(); onClose() }, onError: e => toast(errMsg(e), 'err') })
  return (
    <Dialog title="Add a daily dispensing record" onClose={onClose}>
      <div className="space-y-3">
        <Field label="Item"><select className={inputCls} value={f.item_id} onChange={e => setF({ ...f, item_id: e.target.value })}>{items.map(i => <option key={i.id} value={i.id}>{i.name}</option>)}</select></Field>
        <Field label="Day"><input type="date" className={inputCls} value={f.record_date} max={yesterday()} onChange={e => setF({ ...f, record_date: e.target.value })} /></Field>
        <Field label="Quantity dispensed (totals only)"><input type="number" min={0} className={inputCls} value={f.quantity} onChange={e => setF({ ...f, quantity: Number(e.target.value) })} /></Field>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.stocked_out} onChange={e => setF({ ...f, stocked_out: e.target.checked })} />Item was out of stock that day (excluded from the forecast)</label>
      </div>
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button><Button disabled={m.isPending || !f.item_id} onClick={() => m.mutate()}>Save</Button></div>
    </Dialog>
  )
}

function AddBatch({ items, onClose }: { items: Item[]; onClose: () => void }) {
  const qc = useQueryClient(); const toast = useToast()
  const [f, setF] = useState({ item_id: items[0]?.id ?? '', batch_number: '', nafdac_reg_no: '', expiry_date: '', quantity: 0, packaging_condition: 'sealed', storage_declaration: '' })
  const m = useMutation({ mutationFn: () => api('/inventory/batches', { method: 'POST', body: f }),
    onSuccess: () => { toast('Batch added'); qc.invalidateQueries(); onClose() }, onError: e => toast(errMsg(e), 'err') })
  return (
    <Dialog title="Add a batch" onClose={onClose}>
      <div className="grid gap-3">
        <Field label="Item"><select className={inputCls} value={f.item_id} onChange={e => setF({ ...f, item_id: e.target.value })}>{items.map(i => <option key={i.id} value={i.id}>{i.name}</option>)}</select></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Batch number"><input className={inputCls} value={f.batch_number} onChange={e => setF({ ...f, batch_number: e.target.value })} /></Field>
          <Field label="NAFDAC reg. no."><input className={inputCls} value={f.nafdac_reg_no} onChange={e => setF({ ...f, nafdac_reg_no: e.target.value })} /></Field>
          <Field label="Expiry date"><input type="date" className={inputCls} value={f.expiry_date} onChange={e => setF({ ...f, expiry_date: e.target.value })} /></Field>
          <Field label="Quantity"><input type="number" min={0} className={inputCls} value={f.quantity} onChange={e => setF({ ...f, quantity: Number(e.target.value) })} /></Field>
        </div>
        <Field label="Packaging"><select className={inputCls} value={f.packaging_condition} onChange={e => setF({ ...f, packaging_condition: e.target.value })}>{['sealed', 'opened', 'damaged', 'unknown'].map(p => <option key={p}>{p}</option>)}</select></Field>
        <Field label="Storage declaration" hint="Missing details keep a batch from being offered."><input className={inputCls} value={f.storage_declaration} onChange={e => setF({ ...f, storage_declaration: e.target.value })} /></Field>
      </div>
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button><Button disabled={m.isPending || !f.expiry_date} onClick={() => m.mutate()}>Save batch</Button></div>
    </Dialog>
  )
}

export default function Inventory() {
  const [dlg, setDlg] = useState<'disp' | 'batch' | null>(null)
  const batches = useQuery({ queryKey: ['batches'], queryFn: () => api<Batch[]>('/inventory/batches') })
  const items = useQuery({ queryKey: ['items'], queryFn: () => api<Item[]>('/items') })
  const cov = useQuery({ queryKey: ['coverage'], queryFn: () => api<{ label: string; cases_covered: number | null }>('/coverage') })
  const medItems = (items.data ?? []).filter(i => i.category === 'medicine')
  const [q, setQ] = useState(''); const [cat, setCat] = useState('all'); const [st, setSt] = useState('all')
  const catOf = new Map((items.data ?? []).map(i => [i.id, i.category]))
  const shown = (batches.data ?? []).filter(b => {
    const s = q.trim().toLowerCase()
    return (!s || b.item_name.toLowerCase().includes(s) || (b.batch_number ?? '').toLowerCase().includes(s))
      && (cat === 'all' || catOf.get(b.item_id) === cat) && (st === 'all' || b.status === st)
  })
  const cats = [...new Set((items.data ?? []).map(i => i.category))]
  const stats = [...new Set((batches.data ?? []).map(b => b.status))]
  return (
    <div>
      <PageHeader title="Inventory" subtitle="Batches at your facility." right={<div className="flex gap-2"><Button variant="secondary" onClick={() => setDlg('disp')}>Add dispensing record</Button><Button onClick={() => setDlg('batch')}>Add batch</Button></div>} />
      {cov.data && <Card className="mb-4"><div className="text-sm text-slate-500">{cov.data.label}</div>
        <div className="text-2xl font-semibold text-ink">{cov.data.cases_covered ?? '–'} <span className="text-sm font-normal text-slate-500">cases covered by current supplies (uses pharmacist-set quantities per case)</span></div></Card>}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <input aria-label="Search inventory" placeholder="Search by item or batch number" className={`${inputCls} max-w-xs`} value={q} onChange={e => setQ(e.target.value)} />
        <select aria-label="Filter by category" className={`${inputCls} max-w-[11rem]`} value={cat} onChange={e => setCat(e.target.value)}><option value="all">All categories</option>{cats.map(c => <option key={c} value={c}>{label(c)}</option>)}</select>
        <select aria-label="Filter by status" className={`${inputCls} max-w-[11rem]`} value={st} onChange={e => setSt(e.target.value)}><option value="all">All statuses</option>{stats.map(s => <option key={s} value={s}>{label(s)}</option>)}</select>
        {(q || cat !== 'all' || st !== 'all') && <button className="text-sm text-slate-600 underline" onClick={() => { setQ(''); setCat('all'); setSt('all') }}>Clear</button>}
        <span className="text-xs text-slate-500">{shown.length} of {batches.data?.length ?? 0} batches</span>
      </div>
      {batches.isLoading ? <Loading /> : (
        <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 text-xs uppercase text-slate-500"><tr>{['Item', 'Batch', 'NAFDAC no.', 'Expiry', 'On hand', 'Reserved', 'At risk', 'Status', 'Offerable'].map(h => <th key={h} className="px-4 py-3 font-medium">{h}</th>)}</tr></thead>
            <tbody className="divide-y divide-slate-100">
              {shown.map(b => (
                <tr key={b.id}>
                  <td className="px-4 py-3 font-medium text-ink">{b.item_name}</td><td className="px-4 py-3">{b.batch_number ?? '–'}</td>
                  <td className="px-4 py-3 text-xs">{b.nafdac_reg_no ?? '–'}</td>
                  <td className="px-4 py-3">{b.expiry_date}{b.expired ? <> <Badge tone="red">Expired</Badge></> : b.days_to_expiry !== null && b.days_to_expiry <= 90 ? <> <Badge tone="amber">{b.days_to_expiry}d</Badge></> : null}</td>
                  <td className="px-4 py-3">{b.quantity_on_hand}</td><td className="px-4 py-3">{b.quantity_reserved}</td>
                  <td className="px-4 py-3 text-xs" title={b.at_risk_source ?? 'Units unlikely to be used before expiry'}>{b.at_risk_units ? <span className="font-medium text-amber-700">{b.at_risk_units} units</span> : b.at_risk_units === 0 ? <span className="text-slate-400">None</span> : '–'}</td>
                  <td className="px-4 py-3"><Badge tone={STATUS_TONE[b.status]}>{label(b.status)}</Badge></td>
                  <td className="px-4 py-3 text-xs">{b.ineligible_reasons.length ? <span className="text-amber-700" title={b.ineligible_reasons.join(', ')}>No: {b.ineligible_reasons[0]}</span> : <span className="text-emerald-700">Yes</span>}</td>
                </tr>
              ))}
              {shown.length === 0 && <tr><td colSpan={9} className="px-4 py-6 text-center text-sm text-slate-500">No batches match.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-3 text-xs text-slate-500">A NAFDAC registration number being present does not verify it.</p>
      {dlg === 'disp' && <Dispensing items={medItems} onClose={() => setDlg(null)} />}
      {dlg === 'batch' && <AddBatch items={medItems} onClose={() => setDlg(null)} />}
    </div>
  )
}
