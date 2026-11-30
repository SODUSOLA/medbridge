import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type DemoUser } from '../api'
import type { Batch, Disposition } from '../types'
import { Badge, Button, Card, Dialog, Empty, errMsg, Field, fmt, inputCls, label, Loading, PageHeader, STATUS_TONE, useToast } from '../ui'

type Handler = { id: string; name: string; type: string }
const CATS = ['medicine', 'test_kit', 'sharps', 'gloves', 'sterile_supply', 'packaging', 'lab_plastic']
const HANDLER_TYPE: Record<string, string> = { regulated_disposal: 'disposal', recycle: 'recycler' }

function useAct<T>(fn: (v: T) => Promise<unknown>, done: string, close: () => void) {
  const qc = useQueryClient(); const toast = useToast()
  return useMutation({ mutationFn: fn, onSuccess: () => { toast(done); qc.invalidateQueries(); close() }, onError: e => toast(errMsg(e), 'err') })
}

function Flag({ onClose }: { onClose: () => void }) {
  const batches = useQuery({ queryKey: ['batches'], queryFn: () => api<Batch[]>('/inventory/batches') })
  const [mode, setMode] = useState<'batch' | 'other'>('batch')
  const [f, setF] = useState({ batch_id: '', description: '', category: 'sharps', quantity: 1, contamination: 'unknown', hazardous: 'unknown', unused: false, packaging_condition: 'opened' })
  const m = useAct(() => api('/dispositions', { method: 'POST', body: mode === 'batch'
    ? { batch_id: f.batch_id, contamination: f.contamination, hazardous: f.hazardous, unused: f.unused }
    : { description: f.description, category: f.category, quantity: f.quantity, contamination: f.contamination, hazardous: f.hazardous, unused: f.unused, packaging_condition: f.packaging_condition } }), 'Flagged. Review the suggested route.', onClose)
  const yn = (k: 'contamination' | 'hazardous', l: string) => (
    <Field label={l}><select className={inputCls} value={f[k]} onChange={e => setF({ ...f, [k]: e.target.value })}>{['yes', 'no', 'unknown'].map(o => <option key={o}>{o}</option>)}</select></Field>
  )
  return (
    <Dialog title="Flag an unusable item" onClose={onClose}>
      <div className="mb-3 flex gap-1 rounded-lg bg-slate-100 p-1 text-sm">
        {(['batch', 'other'] as const).map(k => <button key={k} onClick={() => setMode(k)} className={`flex-1 rounded-md py-1.5 ${mode === k ? 'bg-white font-medium shadow-sm' : 'text-slate-600'}`}>{k === 'batch' ? 'A stock batch' : 'Other waste'}</button>)}
      </div>
      <div className="space-y-3">
        {mode === 'batch' ? (
          <>
            <Field label="Batch" hint="Flagging quarantines the whole batch. Batches with reserved stock are rejected.">
              <select className={inputCls} value={f.batch_id} onChange={e => setF({ ...f, batch_id: e.target.value })}>
                <option value="">Choose…</option>
                {batches.data?.filter(b => b.status !== 'disposed').map(b => <option key={b.id} value={b.id}>{b.item_name} · {b.batch_number} · {b.status}{b.expired ? ' · expired' : ''}</option>)}
              </select>
            </Field>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={f.unused} onChange={e => setF({ ...f, unused: e.target.checked })} />Unused</label>
          </>
        ) : (
          <>
            <Field label="Description"><input className={inputCls} value={f.description} onChange={e => setF({ ...f, description: e.target.value })} /></Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Category"><select className={inputCls} value={f.category} onChange={e => setF({ ...f, category: e.target.value })}>{CATS.map(c => <option key={c} value={c}>{label(c)}</option>)}</select></Field>
              <Field label="Quantity"><input type="number" min={1} className={inputCls} value={f.quantity} onChange={e => setF({ ...f, quantity: Number(e.target.value) })} /></Field>
            </div>
            <Field label="Packaging"><select className={inputCls} value={f.packaging_condition} onChange={e => setF({ ...f, packaging_condition: e.target.value })}>{['sealed', 'opened', 'damaged', 'unknown'].map(p => <option key={p}>{p}</option>)}</select></Field>
          </>
        )}
        <div className="grid grid-cols-2 gap-3">{yn('contamination', 'Contaminated?')}{yn('hazardous', 'Hazardous?')}</div>
      </div>
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button>
        <Button disabled={m.isPending || (mode === 'batch' ? !f.batch_id : !f.description)} onClick={() => m.mutate(undefined)}>Flag and get route</Button></div>
    </Dialog>
  )
}

function Confirm({ d, onClose }: { d: Disposition; onClose: () => void }) {
  const [route, setRoute] = useState(d.suggested_route)
  const [reason, setReason] = useState('')
  const m = useAct(() => api(`/dispositions/${d.id}/confirm`, { method: 'POST', body: { route, reason } }), 'Route confirmed', onClose)
  return (
    <Dialog title="Confirm route" onClose={onClose}>
      <p className="mb-3 text-sm text-slate-600">Rule {d.rule_code}: {d.rule_text}</p>
      <Field label="Route (a person confirms every route)"><select className={inputCls} value={route} onChange={e => setRoute(e.target.value)}>
        {d.allowed_routes.map(r => <option key={r} value={r}>{label(r)}{r === d.suggested_route ? ' (suggested)' : ''}</option>)}</select></Field>
      {route !== d.suggested_route && <div className="mt-3"><Field label="Reason for changing the suggestion"><textarea className={inputCls} rows={2} value={reason} onChange={e => setReason(e.target.value)} /></Field></div>}
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button><Button disabled={m.isPending || (route !== d.suggested_route && !reason.trim())} onClick={() => m.mutate(undefined)}>Confirm</Button></div>
    </Dialog>
  )
}

function Handover({ d, onClose }: { d: Disposition; onClose: () => void }) {
  const handlers = useQuery({ queryKey: ['handlers'], queryFn: () => api<Handler[]>('/handlers') })
  const ok = (handlers.data ?? []).filter(h => h.type === HANDLER_TYPE[d.confirmed_route ?? ''])
  const [hid, setHid] = useState('')
  const m = useAct(() => api(`/dispositions/${d.id}/handover`, { method: 'POST', body: { handler_id: hid || ok[0]?.id } }), 'Handover recorded', onClose)
  return (
    <Dialog title="Record handover" onClose={onClose}>
      <Field label="Handler" hint="The handler type must match the confirmed route. Handlers shown are simulated, not real companies."><select className={inputCls} value={hid || ok[0]?.id || ''} onChange={e => setHid(e.target.value)}>{ok.map(h => <option key={h.id} value={h.id}>{h.name}</option>)}</select></Field>
      <p className="mt-3 text-xs text-slate-500">Handing over removes the batch from stock. MedBridge routes and records waste; it does not treat it.</p>
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button><Button disabled={m.isPending || ok.length === 0} onClick={() => m.mutate(undefined)}>Record handover</Button></div>
    </Dialog>
  )
}

function Close({ d, onClose }: { d: Disposition; onClose: () => void }) {
  const [c, setC] = useState('')
  const m = useAct(() => api(`/dispositions/${d.id}/close`, { method: 'POST', body: { certificate_reference: c } }), 'Record closed', onClose)
  return (
    <Dialog title="Close record" onClose={onClose}>
      <Field label="Certificate or receipt reference"><input className={inputCls} value={c} onChange={e => setC(e.target.value)} /></Field>
      <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>Back</Button><Button disabled={m.isPending || !c.trim()} onClick={() => m.mutate(undefined)}>Close record</Button></div>
    </Dialog>
  )
}

export default function DispositionPage() {
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<DemoUser>('/me') })
  const list = useQuery({ queryKey: ['dispositions'], queryFn: () => api<Disposition[]>('/dispositions') })
  const [dlg, setDlg] = useState<{ kind: string; d?: Disposition } | null>(null)
  const officer = me.data?.role === 'waste_officer' || me.data?.role === 'pharmacist'  // PRD: the waste officer may be the pharmacist
  const canFlag = officer
  const close = () => setDlg(null)
  return (
    <div>
      <PageHeader title="Disposition" subtitle="Rules suggest a route. A person confirms it. The handover is recorded here; MedBridge does not treat waste."
        right={canFlag && <Button onClick={() => setDlg({ kind: 'flag' })}>Flag an item</Button>} />
      {list.isLoading ? <Loading /> : !list.data?.length ? <Empty>Nothing flagged yet.</Empty> : (
        <div className="space-y-4">{list.data.map(d => (
          <Card key={d.id}>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div><div className="font-medium text-ink">{d.description}</div><div className="text-sm text-slate-500">{d.quantity} {d.unit} · {label(d.category)} · flagged {fmt(d.created_at)}</div></div>
              <Badge tone={STATUS_TONE[d.status]}>{label(d.status)}</Badge>
            </div>
            <div className="mt-3 rounded-xl bg-slate-50 p-3 text-sm">
              <div><span className="font-medium">Rule {d.rule_code}:</span> {d.rule_text}</div>
              <div className="mt-1 text-slate-600">Suggested: <b>{label(d.suggested_route)}</b>{d.confirmed_route && <> · Confirmed: <b>{label(d.confirmed_route)}</b></>}</div>
              {d.change_reason && <div className="text-xs text-slate-500">Reason for change: “{d.change_reason}”</div>}
              {d.handler && <div className="text-xs text-slate-500">Handler: {d.handler.name}</div>}
              {d.certificate_reference && <div className="text-xs text-slate-500">Certificate/receipt: {d.certificate_reference}</div>}
            </div>
            {officer && (
              <div className="mt-3 flex gap-2">
                {(d.status === 'flagged' || (d.status === 'confirmed' && d.confirmed_route === 'quarantine')) && <Button onClick={() => setDlg({ kind: 'confirm', d })}>{d.status === 'flagged' ? 'Confirm route' : 'Reassess route'}</Button>}
                {d.status === 'confirmed' && d.confirmed_route && ['regulated_disposal', 'recycle'].includes(d.confirmed_route) && <Button onClick={() => setDlg({ kind: 'handover', d })}>Record handover</Button>}
                {d.status === 'handed_over' && <Button onClick={() => setDlg({ kind: 'close', d })}>Close with certificate</Button>}
              </div>
            )}
          </Card>
        ))}</div>
      )}
      {dlg?.kind === 'flag' && <Flag onClose={close} />}
      {dlg?.kind === 'confirm' && dlg.d && <Confirm d={dlg.d} onClose={close} />}
      {dlg?.kind === 'handover' && dlg.d && <Handover d={dlg.d} onClose={close} />}
      {dlg?.kind === 'close' && dlg.d && <Close d={dlg.d} onClose={close} />}
    </div>
  )
}
