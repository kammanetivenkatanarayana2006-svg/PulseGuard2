import { Badge } from './ui'

/* Compatibility wrapper: renders through the unified ui.Badge so status
   pills share one visual treatment (including dark tones) everywhere.
   Labels/tones come only from the real status value passed in. */
const tones = {
  UP: 'success',
  DOWN: 'danger',
  PAUSED: 'neutral',
  OPEN: 'danger',
  RESOLVED: 'success',
  SENT: 'success',
  FAILED: 'danger',
  PENDING: 'warning',
}

const labels = {
  UP: 'Operational',
  DOWN: 'Down',
  PAUSED: 'Paused',
}

export default function StatusBadge({ status, label }) {
  const value = String(status || 'UNKNOWN').toUpperCase()
  return (
    <Badge tone={tones[value] || 'neutral'} dot>
      {label || labels[value] || value}
    </Badge>
  )
}
