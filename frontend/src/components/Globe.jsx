import { useEffect, useRef } from 'react'

/* Illustrative global monitoring network (Prompt 3, Task C).
   Real monitoring-region telemetry does not exist in the backend, so
   this visualization must be labelled illustrative wherever shown.
   Locations use real coordinates. Uses `cobe` (dynamically imported so
   the landing hero does not block on it), pauses off-screen, respects
   prefers-reduced-motion, and cleans up the render loop on unmount. */
// eslint-disable-next-line react-refresh/only-export-components
export const MONITORING_REGIONS = [
  { name: 'US-East', location: [38.9, -77.4] },
  { name: 'EU-Central', location: [50.1, 8.7] },
  { name: 'Mumbai', location: [19.1, 72.9] },
  { name: 'Hyderabad', location: [17.4, 78.5] },
  { name: 'Singapore', location: [1.35, 103.8] },
  { name: 'Tokyo', location: [35.7, 139.7] },
]

export default function Globe({ className = '' }) {
  const canvasRef = useRef(null)
  const wrapRef = useRef(null)

  useEffect(() => {
    const canvas = canvasRef.current
    const wrap = wrapRef.current
    if (!canvas || !wrap) return undefined
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    let globe = null
    let frame = 0
    let phi = 0
    let raf = 0
    let cancelled = false
    let visible = true

    const size = () => {
      const w = wrap.clientWidth || 320
      return Math.min(w, 560)
    }

    const render = () => {
      if (globe && visible && !reduced) {
        // cobe expects onRender(state) to mutate state.phi; we advance
        // phi in the loop below instead.
      }
    }
    void render

    let cleanupObserver = null
    ;(async () => {
      try {
        const mod = await import('cobe')
        const createGlobe = mod.default
        if (cancelled || !canvasRef.current) return
        const s = size()
        globe = createGlobe(canvas, {
          devicePixelRatio: 2,
          width: s * 2,
          height: s * 2,
          phi: 0,
          theta: 0.25,
          dark: 1,
          diffuse: 1.1,
          mapSamples: 12000,
          mapBrightness: 6,
          baseColor: [0.25, 0.35, 0.55],
          markerColor: [0.15, 0.83, 0.93],
          glowColor: [0.15, 0.35, 0.8],
          markers: MONITORING_REGIONS.map((r) => ({ location: r.location, size: 0.06 })),
          offset: [0, 0],
          scale: 1.05,
          onRender: (state) => { state.phi = phi },
        })
        canvas.style.width = `${s}px`
        canvas.style.height = `${s}px`
        if (reduced) { phi = 0.6; globe.update?.(); return }
        const loop = () => {
          if (cancelled) return
          if (visible) { phi += 0.004; globe.update?.() }
          raf = requestAnimationFrame(loop)
        }
        raf = requestAnimationFrame(loop)
        const onResize = () => { /* canvas is square-fixed; no relayout needed */ }
        window.addEventListener('resize', onResize)
        cleanupObserver = () => window.removeEventListener('resize', onResize)
        if ('IntersectionObserver' in window) {
          const io = new IntersectionObserver((entries) => { visible = entries[0]?.isIntersecting ?? true }, { threshold: 0.05 })
          io.observe(wrap)
          const prev = cleanupObserver
          cleanupObserver = () => { io.disconnect(); prev?.() }
        }
      } catch {
        // WebGL/cobe unavailable: the accessible fallback list below remains.
      }
    })()

    return () => {
      cancelled = true
      cancelAnimationFrame(raf)
      cancelAnimationFrame(frame)
      cleanupObserver?.()
      try { globe?.destroy?.() } catch { /* ignore */ }
    }
  }, [])

  return (
    <div ref={wrapRef} className={className}>
      <canvas
        ref={canvasRef}
        role="img"
        aria-label="Illustrative globe showing PulseGuard monitoring regions: US-East, EU-Central, Mumbai, Hyderabad, Singapore, and Tokyo. This is an illustrative network visualization, not live regional probe telemetry."
        className="mx-auto block max-w-full drop-shadow-[0_0_45px_rgba(34,211,238,0.22)]"
        style={{ width: 'min(100%, 560px)', aspectRatio: '1 / 1' }}
      />
      <ul className="mt-3 flex flex-wrap justify-center gap-1.5" aria-label="Illustrative monitoring regions">
        {MONITORING_REGIONS.map((r) => (
          <li key={r.name} className="rounded-full border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 dark:border-slate-700 dark:text-slate-300">
            <span className="mr-1.5 inline-block h-1.5 w-1.5 rounded-full bg-cyan-400 align-middle" aria-hidden="true" />
            {r.name}
          </li>
        ))}
      </ul>
      <p className="mt-2 text-center text-xs text-slate-500">Illustrative global network — not live regional probe telemetry.</p>
    </div>
  )
}
