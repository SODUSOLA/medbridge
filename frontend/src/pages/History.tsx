import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import { Badge, Empty, fmt, label, Loading, PageHeader } from '../ui'

type Ev = { id: string; action: string; entity_type: string; created_at: string; own_facility: boolean; detail: Record<string, unknown> }

export default function History() {
  const q = useQuery({ queryKey: ['audit'], queryFn: () => api<Ev[]>('/audit') })
  return (
    <div>
      <PageHeader title="History" subtitle="Every approval, stock change and agent action. Entries can only be added, never edited." />
      {q.isLoading ? <Loading /> : !q.data?.length ? <Empty>No history yet.</Empty> : (
        <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
          <ul className="divide-y divide-slate-100">
            {q.data.map(e => (
              <li key={e.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-sm">
                <div><span className="font-medium text-ink">{label(e.action.replace('.', ' · '))}</span>{' '}
                  {!e.own_facility && <Badge>Other facility</Badge>}
                  {e.own_facility && Object.keys(e.detail).length > 0 && <span className="ml-2 text-xs text-slate-500">{Object.entries(e.detail).map(([k, v]) => `${k}: ${String(v)}`).join(' · ')}</span>}</div>
                <span className="text-xs text-slate-500">{fmt(e.created_at)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}
