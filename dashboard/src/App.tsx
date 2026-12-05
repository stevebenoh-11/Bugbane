import { lazy, Suspense, type ReactNode } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router'
import { AuthProvider, useAuth } from './auth/auth'
import { Layout } from './components/Layout'
import { PageSkeleton } from './components/Skeleton'
import { Spinner } from './components/ui'
import LoginPage from './pages/LoginPage'

// Pages are split per route so React Flow / Recharts load only where they are used.
const OverviewPage = lazy(() => import('./pages/OverviewPage'))
const IncidentsPage = lazy(() => import('./pages/IncidentsPage'))
const IncidentDetailPage = lazy(() => import('./pages/incident/IncidentDetailPage'))
const ApprovalsPage = lazy(() => import('./pages/ApprovalsPage'))
const ChaosPage = lazy(() => import('./pages/ChaosPage'))
const SecurityPage = lazy(() => import('./pages/SecurityPage'))
const KnowledgeBasePage = lazy(() => import('./pages/KnowledgeBasePage'))
const EvalPage = lazy(() => import('./pages/EvalPage'))
const AuditPage = lazy(() => import('./pages/AuditPage'))
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'))

function RequireAuth({ children }: { children: ReactNode }) {
  const { user } = useAuth()
  const location = useLocation()
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
  return children
}

function page(node: ReactNode) {
  return <Suspense fallback={<PageSkeleton />}>{node}</Suspense>
}

function AppRoutes() {
  const { ready } = useAuth()
  if (!ready) {
    return (
      <div className="center-screen">
        <Spinner />
      </div>
    )
  }
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route index element={page(<OverviewPage />)} />
        <Route path="incidents" element={page(<IncidentsPage />)} />
        <Route path="incidents/:id" element={page(<IncidentDetailPage />)} />
        <Route path="approvals" element={page(<ApprovalsPage />)} />
        <Route path="chaos" element={page(<ChaosPage />)} />
        <Route path="security" element={page(<SecurityPage />)} />
        <Route path="kb" element={page(<KnowledgeBasePage />)} />
        <Route path="eval" element={page(<EvalPage />)} />
        <Route path="audit" element={page(<AuditPage />)} />
        <Route path="*" element={page(<NotFoundPage />)} />
      </Route>
    </Routes>
  )
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </AuthProvider>
  )
}
