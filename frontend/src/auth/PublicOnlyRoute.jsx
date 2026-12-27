import { Navigate } from 'react-router-dom'
import { useAuth } from './AuthContext'
import { LoadingState } from '../components/States'

export default function PublicOnlyRoute({ children }) {
  const { token, loading } = useAuth()
  if (loading) return <LoadingState label="Checking your session…" />
  if (token) return <Navigate to="/dashboard" replace />
  return children
}
