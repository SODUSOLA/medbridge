import { useState } from 'react'
import { NavLink, Route, Routes, Navigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, getUser, setUser, type DemoUser } from './api'
import Overview from './pages/Overview'
import Rescue from './pages/Rescue'
import Transfers from './pages/Transfers'
import Inventory from './pages/Inventory'
import DispositionPage from './pages/Disposition'
import History from './pages/History'
import Illness from './pages/Illness'
import Supply from './pages/Supply'
import { ToastProvider } from './ui'

const NAV = [
  { to: '/', label: 'Overview' },
  { to: '/illness', label: 'Illness outlook' },
  { to: '/rescue', label: 'Shortage rescue' },
  { to: '/transfers', label: 'Transfers' },
  { to: '/inventory', label: 'Inventory' },
  { to: '/supply', label: 'Supply planning' },
  { to: '/disposition', label: 'Disposition' },
  { to: '/history', label: 'History' },
]

function SignIn({ onDone }: { onDone: () => void }) {
  const { data = [] } = useQuery({ queryKey: ['demo-users'], queryFn: () => api<DemoUser[]>('/demo-users') })
  return (
    <div className="min-h-screen grid place-items-center p-6">
      <div className="w-full max-w-md bg-white rounded-2xl shadow-sm border border-slate-200 p-8">
        <div className="text-2xl font-semibold text-ink">MedBridge</div>
        <p className="text-slate-500 mt-1 text-sm">Choose who you are signing in as. Prototype accounts only.</p>
        <div className="mt-6 space-y-2">
          {data.map(u => (
            <button key={u.id} onClick={() => { setUser(u.email); onDone() }}
              className="w-full text-left rounded-xl border border-slate-200 px-4 py-3 hover:border-brand hover:bg-teal-50 transition">
              <div className="font-medium">{u.full_name}</div>
              <div className="text-xs text-slate-500">{u.facility_name ?? 'Platform'} · {u.role.replace('_', ' ')}</div>
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}

export default function App() {
  const qc = useQueryClient()
  const [signedIn, setSignedIn] = useState(!!getUser())
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<DemoUser>('/me'), enabled: signedIn })
  if (!signedIn || me.isError) return <SignIn onDone={() => { qc.clear(); setSignedIn(true) }} />
  return (
    <ToastProvider>
    <div className="min-h-screen flex">
      <aside className="w-60 shrink-0 bg-ink text-slate-200 flex flex-col sticky top-0 h-screen self-start overflow-y-auto">
        <div className="px-5 py-5 text-lg font-semibold text-white">MedBridge</div>
        <nav className="flex-1 px-3 space-y-1">
          {NAV.map(n => (
            <NavLink key={n.to} to={n.to} end={n.to === '/'}
              className={({ isActive }) => `block rounded-lg px-3 py-2 text-sm ${isActive ? 'bg-brand text-white' : 'hover:bg-slate-800'}`}>
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="p-4 border-t border-slate-700 text-xs">
          <div className="text-white font-medium">{me.data?.full_name}</div>
          <div className="text-slate-400">{me.data?.facility_name} · {me.data?.role.replace('_', ' ')}</div>
          <button className="mt-2 underline text-slate-300" onClick={() => { setUser(null); qc.clear(); setSignedIn(false) }}>Switch user</button>
        </div>
      </aside>
      <div className="flex-1 min-w-0">
      <div className="border-b border-amber-200 bg-amber-50 px-8 py-1.5 text-xs text-amber-900">Simulated data · prototype · not for real medical use</div>
      <main className="p-8 max-w-6xl">
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/illness" element={<Illness />} />
          <Route path="/rescue" element={<Rescue />} />
          <Route path="/transfers" element={<Transfers />} />
          <Route path="/inventory" element={<Inventory />} />
          <Route path="/supply" element={<Supply />} />
          <Route path="/disposition" element={<DispositionPage />} />
          <Route path="/history" element={<History />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
      </div>
    </div>
    </ToastProvider>
  )
}
