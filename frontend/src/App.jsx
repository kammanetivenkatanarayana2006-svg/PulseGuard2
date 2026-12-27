import { lazy, Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import ProtectedRoute from './auth/ProtectedRoute'
import PublicOnlyRoute from './auth/PublicOnlyRoute'
import RoleRoute from './auth/RoleRoute'
import Layout from './components/Layout'
import ErrorBoundary from './components/ErrorBoundary'

const LandingPage = lazy(() => import('./pages/LandingPage'))
const OtpLoginPage = lazy(() => import('./pages/OtpLoginPage'))
const LoginPage = lazy(() => import('./pages/LoginPage'))
const RegisterPage = lazy(() => import('./pages/RegisterPage'))
const ForgotPasswordPage = lazy(() => import('./pages/ForgotPasswordPage'))
const DashboardPage = lazy(() => import('./pages/DashboardPage'))
const MonitorsPage = lazy(() => import('./pages/MonitorsPage'))
const MonitorFormPage = lazy(() => import('./pages/MonitorFormPage'))
const MonitorDetailPage = lazy(() => import('./pages/MonitorDetailPage'))
const IncidentsPage = lazy(() => import('./pages/IncidentsPage'))
const IncidentDetailPage = lazy(() => import('./pages/IncidentDetailPage'))
const NotificationSettingsPage = lazy(() => import('./pages/NotificationSettingsPage'))
const NotificationsPage = lazy(() => import('./pages/NotificationsPage'))
const AiopsPage = lazy(() => import('./pages/AiopsPage'))
const UserSettingsPage = lazy(() => import('./pages/UserSettingsPage'))
const PublicStatusPage = lazy(() => import('./pages/PublicStatusPage'))
const AdminDashboardPage = lazy(() => import('./pages/AdminDashboardPage'))
const AdminLoginPage = lazy(() => import('./pages/AdminLoginPage'))
const AdminRegisterPage = lazy(() => import('./pages/AdminRegisterPage'))
const AdminInvitationsPage = lazy(() => import('./pages/AdminInvitationsPage'))
const AdminUsersPage = lazy(() => import('./pages/AdminUsersPage'))
const AdminUserDetailPage = lazy(() => import('./pages/AdminUserDetailPage'))
const AdminHealthPage = lazy(() => import('./pages/AdminHealthPage'))
const AdminAuditLogsPage = lazy(() => import('./pages/AdminAuditLogsPage'))
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'))

function RouteFallback() {
  return (
    <div className="mx-auto flex min-h-[60vh] w-full max-w-7xl flex-col gap-4 px-4 py-8" role="status" aria-live="polite">
      <span className="sr-only">Loading page…</span>
      <div className="h-7 w-48 animate-pulse rounded-lg bg-slate-200 dark:bg-slate-800" />
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }).map((_, index) => (
          <div key={index} className="h-24 animate-pulse rounded-2xl bg-slate-200/80 dark:bg-slate-800" />
        ))}
      </div>
      <div className="h-72 animate-pulse rounded-2xl bg-slate-200/70 dark:bg-slate-800" />
    </div>
  )
}

export default function App() {
  return (
    <ErrorBoundary>
    <Suspense fallback={<RouteFallback />}>
      <Routes>
        <Route path="/" element={<LandingPage />} />
        <Route path="/login/otp" element={<PublicOnlyRoute><OtpLoginPage /></PublicOnlyRoute>} />
        <Route path="/login" element={<PublicOnlyRoute><LoginPage /></PublicOnlyRoute>} />
        <Route path="/admin/login" element={<PublicOnlyRoute><AdminLoginPage /></PublicOnlyRoute>} />
        <Route path="/admin/register" element={<PublicOnlyRoute><AdminRegisterPage /></PublicOnlyRoute>} />
        <Route path="/register" element={<PublicOnlyRoute><RegisterPage /></PublicOnlyRoute>} />
        <Route path="/forgot-password" element={<PublicOnlyRoute><ForgotPasswordPage /></PublicOnlyRoute>} />
        <Route path="/status/:username" element={<PublicStatusPage />} />

        <Route
          element={
            <ProtectedRoute>
              <Layout />
            </ProtectedRoute>
          }
        >
          <Route path="/dashboard" element={<DashboardPage />} />
          <Route path="/monitors" element={<MonitorsPage />} />
          <Route path="/monitors/new" element={<MonitorFormPage />} />
          <Route path="/monitors/:id" element={<MonitorDetailPage />} />
          <Route path="/monitors/:id/edit" element={<MonitorFormPage />} />
          <Route path="/incidents" element={<IncidentsPage />} />
          <Route path="/incidents/:id" element={<IncidentDetailPage />} />
          <Route path="/aiops" element={<AiopsPage />} />
          <Route path="/notifications" element={<NotificationsPage />} />
          <Route path="/settings/notifications" element={<NotificationSettingsPage />} />
          <Route path="/settings" element={<UserSettingsPage />} />
          <Route path="/admin" element={<RoleRoute role="admin"><AdminDashboardPage /></RoleRoute>} />
          <Route path="/admin/users" element={<RoleRoute role="admin"><AdminUsersPage /></RoleRoute>} />
          <Route path="/admin/users/:id" element={<RoleRoute role="admin"><AdminUserDetailPage /></RoleRoute>} />
          <Route path="/admin/invitations" element={<RoleRoute role="admin"><AdminInvitationsPage /></RoleRoute>} />
          <Route path="/admin/health" element={<RoleRoute role="admin"><AdminHealthPage /></RoleRoute>} />
          <Route path="/admin/audit-logs" element={<RoleRoute role="admin"><AdminAuditLogsPage /></RoleRoute>} />
        </Route>

        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </Suspense>
    </ErrorBoundary>
  )
}
