export type DemoUser = { id: string; full_name: string; email: string; role: string; facility_id: string | null; facility_name: string | null }

export class ApiError extends Error {
  code: string
  status: number
  details: Record<string, unknown>
  constructor(code: string, message: string, status: number, details: Record<string, unknown> = {}) {
    super(message)
    this.code = code
    this.status = status
    this.details = details
  }
}

let currentUser: string | null = localStorage.getItem('demoUser')
export const getUser = () => currentUser
export function setUser(email: string | null) {
  currentUser = email
  if (email) localStorage.setItem('demoUser', email); else localStorage.removeItem('demoUser')
}

export async function downloadReport(): Promise<void> {
  const headers: Record<string, string> = {}
  if (currentUser) headers['X-Demo-User'] = currentUser
  const res = await fetch('/api/v1/reports/facility.csv', { headers })
  if (!res.ok) throw new ApiError('error', 'The report could not be created.', res.status)
  const url = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = url; a.download = 'medbridge-facility-report-simulated.csv'; a.click()
  URL.revokeObjectURL(url)
}

export async function api<T>(path: string, opts: { method?: string; body?: unknown; idem?: string } = {}): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (currentUser) headers['X-Demo-User'] = currentUser
  if (opts.idem) headers['Idempotency-Key'] = opts.idem
  const res = await fetch(`/api/v1${path}`, { method: opts.method ?? 'GET', headers, body: opts.body ? JSON.stringify(opts.body) : undefined })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const e = data?.error ?? {}
    throw new ApiError(e.code ?? 'error', e.message ?? 'Something went wrong.', res.status, e.details ?? {})
  }
  return data as T
}
