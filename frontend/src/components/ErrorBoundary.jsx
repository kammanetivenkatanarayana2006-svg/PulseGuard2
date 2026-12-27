import { Component } from 'react'
import { TriangleAlert } from 'lucide-react'

/* Prompt 9: a render error anywhere must not blank the whole app.
   Shows a recoverable fallback instead of a white screen. */
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error) {
    // Deliberately no error details/state in telemetry; the message
    // stays in the browser console for local debugging only.
    console.error('PulseGuard UI error boundary caught:', error?.message)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="flex min-h-screen items-center justify-center px-4 py-10">
        <div className="card w-full max-w-md p-6 text-center" role="alert">
          <span className="mx-auto mb-3 inline-flex rounded-full bg-amber-50 p-3 text-amber-600 dark:bg-amber-500/10">
            <TriangleAlert className="h-6 w-6" aria-hidden="true" />
          </span>
          <h1 className="text-lg font-semibold text-slate-900 dark:text-white">Something went wrong</h1>
          <p className="mt-2 text-sm text-slate-500">
            The page hit an unexpected error. Your data is unaffected — reloading usually resolves it.
          </p>
          <button type="button" className="btn-primary mt-5" onClick={() => window.location.reload()}>
            Reload PulseGuard
          </button>
        </div>
      </div>
    )
  }
}
