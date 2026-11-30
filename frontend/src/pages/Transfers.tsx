import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../api'
import type { Transfer } from '../types'
import { Badge, Button, Card, Dialog, Empty, errMsg, Field, fmt, inputCls, label, Loading, PageHeader, STATUS_TONE, useToast } from '../ui'

type ActionDef = { label: string; path: string; tone?: 'primary' | 'danger' | 'secondary'; dialog?: 'check' | 'receipt' | 'reason' | 'dispatch' | 'delay' | 'problem' }
const ACTIONS: Record<string, ActionDef> = {
  donor_approve: { label: 'Approve and reserve', path: 'donor-approve', dialog: 'check' },
  accept: { label: 'Accept offer', path: 'accept' },
  decline: { label: 'Decline', path: 'decline', tone: 'danger', dialog: 'reason' },
  cancel: { label: 'Cancel', path: 'cancel', tone: 'danger', dialog: 'reason' },
  mark_preparing: { label: 'Start preparing', path: 'mark-preparing' },
  mark_ready: { label: 'Mark ready for pickup', path: 'mark-ready' },
  dispatch: { label: 'Dispatch', path: 'dispatch', dialog: 'dispatch' },
  update_delay: { label: 'Post delay update', path: 'delay', tone: 'secondary', dialog: 'delay' },
  mark_arrived: { label: 'Mark arrived', path: 'mark-arrived' },
  receive: { label: 'Confirm receipt', path: 'receive', dialog: 'receipt' },
  reject_receipt: { label: 'Reject at receipt', path: 'reject-receipt', tone: 'danger', dialog: 'reason' },
  report_problem: { label: 'Report a problem', path: 'report-problem', tone: 'secondary', dialog: 'problem' },
}
const EVENT_TEXT: Record<string, string> = {
  requested: 'Request created', donor_approved: 'Donor approved and reserved stock', accepted: 'Receiver accepted',
  preparing: 'Donor started preparing', ready_for_pickup: 'Marked ready for pickup', dispatched: 'Dispatched',
  arrived: 'Arrival recorded by receiver', received: 'Receipt confirmed', rejected_at_receipt: 'Rejected at receipt',
  declined: 'Declined', cancelled: 'Cancelled', expired: 'Expired (time limit)', delay_update: 'Delay update', problem_reported: 'Problem reported',
}

function Stepper({ t }: { t: Transfer }) {
  return (
    <div>
      <ol className="flex flex-wrap gap-y-3">
        {t.steps.map((s, i) => {
          const dot = s.state === 'done' ? 'bg-brand text-white' : s.state === 'current' ? 'bg-white ring-2 ring-brand text-brand' : 'bg-slate-100 text-slate-400'
          return (
            <li key={s.key} className="flex w-1/4 min-w-[110px] flex-col pr-2">
              <div className="flex items-center">
                <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-xs font-semibold ${dot}`}>{s.state === 'done' ? '✓' : i + 1}</span>
                {i < t.steps.length - 1 && <span className={`ml-1 h-0.5 flex-1 ${s.state === 'done' ? 'bg-brand' : 'bg-slate-200'}`} />}
              </div>
              <span className={`mt-1 text-xs ${s.state === 'upcoming' || s.state === 'not_reached' ? 'text-slate-400' : 'font-medium text-slate-700'}`}>{s.label}</span>
              <span className="text-[11px] text-slate-400">{s.at ? fmt(s.at) : s.state === 'current' ? 'Current step' : s.state === 'not_reached' ? 'Not reached' : ''}</span>
            </li>
          )
        })}
      </ol>
      {(() => {
        const donor = t.my_side === 'donor'; const o = (t.donor.name === undefined ? '' : donor ? t.receiver.name : t.donor.name)
        const msg = t.status === 'requested' ? (donor ? 'Your step: approve and reserve the stock. The receiver can accept only after that.' : `Waiting for ${o} to approve and reserve the stock. Your "Accept offer" button appears after they approve.`)
          : t.status === 'donor_approved' ? (donor ? `Stock reserved. Waiting for ${o} to accept the offer.` : 'Your step: accept the offer (or decline).')
          : null
        return msg && <p className="mt-3 rounded-lg bg-sky-50 px-3 py-2 text-sm text-sky-900">{msg}</p>
      })()}
      {t.status === 'declined' && t.kind === 'shortage' && t.my_side === 'receiver' && (
        <p className="mt-3 rounded-lg bg-sky-50 px-3 py-2 text-sm text-sky-900">Declined. The agent looks for another safe donor and, if none can cover the need, drafts a purchase request (never sent). See <Link to="/supply" className="underline">Supply planning</Link> or <Link to="/rescue" className="underline">Shortage rescue</Link>.</p>
      )}
      {t.terminal && <div className="mt-3"><Badge tone={STATUS_TONE[t.terminal.key]}>{t.terminal.label}{t.terminal.at ? ` · ${fmt(t.terminal.at)}` : ''}</Badge></div>}
    </div>
  )
}

function ActionDialog({ t, action, onClose }: { t: Transfer; action: string; onClose: () => void }) {
  const def = ACTIONS[action]
  const qc = useQueryClient()
  const toast = useToast()
  const [checked, setChecked] = useState(false)
  const [text, setText] = useState('')
  const [eta, setEta] = useState('')
  const mut = useMutation({
    mutationFn: () => {
      const iso = eta ? new Date(eta).toISOString() : null
      const body =
        def.dialog === 'check' ? { physical_check_confirmed: checked }
        : def.dialog === 'dispatch' ? { physical_check_confirmed: checked, expected_arrival: iso }
        : def.dialog === 'receipt' ? { receipt_check_confirmed: checked }
        : def.dialog === 'delay' ? { note: text, expected_arrival: iso }
        : { note: text, reason: text }
      return api<Transfer>(`/transfers/${t.id}/${def.path}`, { method: 'POST', body })
    },
    onSuccess: () => { toast(`${def.label}: done`); qc.invalidateQueries(); onClose() },
    onError: e => toast(errMsg(e), 'err'),
  })
  const needsCheck = def.dialog === 'check' || def.dialog === 'dispatch' || def.dialog === 'receipt'
  const checkText = def.dialog === 'receipt' ? 'I checked the delivery on receipt.' : 'I physically checked batch, expiry, storage and packaging.'
  const disabled = mut.isPending || (needsCheck && !checked) || ((def.dialog === 'problem') && !text.trim())
    || (def.dialog === 'delay' && !text.trim() && !eta)
  return (
    <Dialog title={def.label} onClose={onClose}>
      <p className="mb-4 text-sm text-slate-500">{t.item_name} · {t.quantity} units · {t.donor.name} to {t.receiver.name}</p>
      <div className="space-y-4">
        {needsCheck && <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={checked} onChange={e => setChecked(e.target.checked)} />{checkText}</label>}
        {(def.dialog === 'dispatch' || def.dialog === 'delay') && <Field label="Expected arrival (optional)"><input type="datetime-local" className={inputCls} value={eta} onChange={e => setEta(e.target.value)} /></Field>}
        {(def.dialog === 'reason' || def.dialog === 'problem' || def.dialog === 'delay') && (
          <Field label={def.dialog === 'problem' ? 'What is the problem?' : def.dialog === 'delay' ? 'Note' : 'Reason'} hint="Visible to both facilities. Never shared with the AI model.">
            <textarea className={inputCls} rows={3} value={text} onChange={e => setText(e.target.value)} />
          </Field>
        )}
        {def.dialog === 'problem' && <p className="text-xs text-slate-500">Reporting a problem does not change the status or move any stock.</p>}
      </div>
      <div className="mt-6 flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>Back</Button>
        <Button variant={def.tone === 'danger' ? 'danger' : 'primary'} disabled={disabled} onClick={() => mut.mutate()}>{mut.isPending ? 'Working…' : def.label}</Button>
      </div>
    </Dialog>
  )
}

function TransferCard({ t }: { t: Transfer }) {
  const [open, setOpen] = useState<string | null>(null)
  const qc = useQueryClient()
  const toast = useToast()
  const quick = useMutation({
    mutationFn: (a: string) => api<Transfer>(`/transfers/${t.id}/${ACTIONS[a].path}`, { method: 'POST', body: {} }),
    onSuccess: (_d, a) => { toast(`${ACTIONS[a].label}: done`); qc.invalidateQueries() },
    onError: e => toast(errMsg(e), 'err'),
  })
  const run = (a: string) => (ACTIONS[a].dialog ? setOpen(a) : quick.mutate(a))
  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="font-medium text-ink">{t.item_name}</div>
          <div className="mt-0.5 text-sm text-slate-500">{t.quantity} units · {t.donor.name} → {t.receiver.name}</div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={t.my_side === 'donor' ? 'blue' : 'teal'}>{t.my_side === 'donor' ? 'Outgoing' : 'Incoming'}</Badge>
          {t.kind === 'expiry_rescue' && <Badge tone="amber">Expiry rescue</Badge>}
          {t.created_via === 'agent' && <Badge>Requested by agent</Badge>}
          {t.overdue && <Badge tone="red">Overdue</Badge>}
          <Badge tone={STATUS_TONE[t.status]}>{label(t.status)}</Badge>
        </div>
      </div>
      <div className="mt-5"><Stepper t={t} /></div>
      {t.overdue && <p className="mt-3 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">Overdue: {t.overdue_note} Please contact the other facility.</p>}
      {t.expected_arrival && t.status === 'dispatched' && !t.overdue && <p className="mt-3 text-sm text-slate-600">Expected arrival: {fmt(t.expected_arrival)}</p>}
      {t.lines.length > 0 && (
        <div className="mt-4 rounded-xl bg-slate-50 p-3 text-xs text-slate-600">
          <div className="mb-1 font-medium text-slate-700">Batch details for this transfer</div>
          {t.lines.map((l, i) => <div key={i}>Batch {l.batch_number} · expires {l.expiry_date} · {l.quantity} units · {l.packaging_condition} · NAFDAC {l.nafdac_reg_no} (present, not verified)</div>)}
        </div>
      )}
      {t.my_side === 'receiver' && t.safe_note && ['requested'].includes(t.status) && <p className="mt-3 text-xs text-slate-500">{t.safe_note}</p>}
      {t.donor_calc && (
        <details className="mt-3 text-xs text-slate-600"><summary className="cursor-pointer font-medium">Your calculation (only you can see this)</summary>
          <div className="mt-1">Available {t.donor_calc.available} · daily forecast {t.donor_calc.daily_forecast?.toFixed(1)} · protected {t.donor_calc.protected?.toFixed(0)} · safe to share {t.donor_calc.safe_to_share}</div></details>
      )}
      <details className="mt-3 text-sm" open={t.events.some(e => e.event_type === 'problem_reported' || e.event_type === 'delay_update')}>
        <summary className="cursor-pointer text-slate-600">History ({t.events.length}) · status updates recorded by staff</summary>
        <ul className="mt-2 space-y-1.5 border-l-2 border-slate-200 pl-3">
          {t.events.map((e, i) => (
            <li key={i} className="text-xs text-slate-600">
              <span className={e.event_type === 'problem_reported' ? 'font-medium text-rose-700' : 'font-medium text-slate-700'}>{EVENT_TEXT[e.event_type] ?? label(e.event_type)}</span>
              {' '}· {e.actor_type === 'agent' ? 'Agent' : e.actor_type === 'system' ? 'System' : e.facility_name} · {fmt(e.created_at)}
              {e.expected_arrival && <> · {e.event_type === 'delay_update' ? 'new expected' : 'expected'} arrival {fmt(e.expected_arrival)}</>}
              {e.note && <div className="text-slate-500">“{e.note}”</div>}
            </li>
          ))}
        </ul>
      </details>
      {t.next_actions.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2 border-t border-slate-100 pt-4">
          {t.next_actions.map(a => <Button key={a} variant={ACTIONS[a].tone ?? 'primary'} disabled={quick.isPending} onClick={() => run(a)}>{ACTIONS[a].label}</Button>)}
        </div>
      )}
      {open && <ActionDialog t={t} action={open} onClose={() => setOpen(null)} />}
    </Card>
  )
}

export default function Transfers() {
  const [tab, setTab] = useState<'all' | 'incoming' | 'outgoing'>('all')
  const q = useQuery({ queryKey: ['transfers'], queryFn: () => api<Transfer[]>('/transfers'), refetchInterval: 5000 })
  const list = (q.data ?? []).filter(t => tab === 'all' || (tab === 'incoming' ? t.my_side === 'receiver' : t.my_side === 'donor'))
  return (
    <div>
      <PageHeader title="Transfers" subtitle="Status updates recorded by staff. This is not live GPS tracking."
        right={<Button variant="secondary" onClick={() => q.refetch()}>{q.isFetching ? 'Refreshing…' : 'Refresh'}</Button>} />
      <div className="mb-4 flex gap-1 rounded-lg bg-slate-200/60 p-1 text-sm w-fit">
        {(['all', 'incoming', 'outgoing'] as const).map(k => (
          <button key={k} onClick={() => setTab(k)} className={`rounded-md px-3 py-1.5 capitalize ${tab === k ? 'bg-white font-medium shadow-sm' : 'text-slate-600'}`}>{k}</button>
        ))}
      </div>
      {q.isLoading ? <Loading /> : list.length === 0 ? <Empty>No transfers yet. Start one from Shortage rescue.</Empty>
        : <div className="space-y-4">{list.map(t => <TransferCard key={t.id} t={t} />)}</div>}
      <p className="mt-4 text-xs text-slate-400">Updates refresh about every 5 seconds.</p>
    </div>
  )
}
