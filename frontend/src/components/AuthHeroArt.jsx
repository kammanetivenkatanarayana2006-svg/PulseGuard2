import { Activity, HeartPulse, Radar, ShieldCheck } from 'lucide-react'

/* Illustrative animated network-globe artwork for the auth split screen.
   Built from local SVG + CSS only (no external assets, no new deps).
   Every visual here is decorative: the accompanying labels make no
   live-telemetry claims, and the panel footer explicitly says so.

   All paint comes from theme-aware CSS classes/variables defined on
   .pg-auth-visual (dark defaults, light overrides under
   :root:not(.dark)), so switching themes repaints the entire artwork
   immediately without duplicating the SVG or reloading the page. */

const CENTER = 280
const GLOBE_R = 150

const sphereChord = (dy) => Math.sqrt(Math.max(0, GLOBE_R * GLOBE_R - dy * dy))

/* Curved latitude lines clipped to the sphere silhouette. */
const LATITUDES = [-112, -76, -38, 0, 38, 76, 112].map((dy) => {
  const chord = sphereChord(dy)
  return { cy: CENTER + dy, rx: chord, ry: Math.max(9, chord * 0.19) }
})

/* Meridian ellipses: rx=0 would be a straight line, handled separately. */
const LONGITUDES = [40, 78, 112, 136].map((rx) => ({ rx }))

/* Canonical points on/near the globe surface for the network mesh. */
const MESH_NODES = [
  { x: 198, y: 214 }, { x: 262, y: 182 }, { x: 332, y: 198 },
  { x: 372, y: 252 }, { x: 390, y: 322 }, { x: 344, y: 366 },
  { x: 284, y: 382 }, { x: 220, y: 352 }, { x: 176, y: 296 },
  { x: 248, y: 270 }, { x: 318, y: 288 }, { x: 300, y: 232 },
]

const MESH_LINKS = [
  [0, 1], [1, 2], [2, 3], [3, 4], [4, 5], [5, 6], [6, 7], [7, 8], [8, 0],
  [0, 9], [1, 11], [2, 11], [9, 10], [10, 5], [9, 7], [10, 4], [11, 10],
  [8, 9], [6, 10],
]

const MESH_NODE_TONES = ['turquoise', 'cyan', 'blue', 'violet']

/* Ambient particles: varied sizes, tones and animation delays so they
   never blink in unison. Some live inside the globe, some outside. */
const PARTICLES = [
  { x: 120, y: 150, r: 2.6, tone: 'cyan', dur: 4.4, delay: -0.4 },
  { x: 205, y: 96, r: 1.8, tone: 'turquoise', dur: 5.6, delay: -1.8 },
  { x: 336, y: 104, r: 3.1, tone: 'cyan', dur: 6.2, delay: -2.6 },
  { x: 452, y: 168, r: 2.2, tone: 'blue', dur: 5.1, delay: -3.3 },
  { x: 486, y: 300, r: 1.7, tone: 'violet', dur: 6.8, delay: -0.9 },
  { x: 430, y: 438, r: 2.8, tone: 'turquoise', dur: 4.9, delay: -2.1 },
  { x: 322, y: 486, r: 2.0, tone: 'mint', dur: 5.8, delay: -4.0 },
  { x: 186, y: 464, r: 2.4, tone: 'cyan', dur: 6.5, delay: -1.2 },
  { x: 88, y: 362, r: 1.9, tone: 'blue', dur: 5.3, delay: -3.7 },
  { x: 70, y: 236, r: 1.5, tone: 'turquoise', dur: 7.1, delay: -0.2 },
  { x: 244, y: 238, r: 2.1, tone: 'mint', dur: 4.6, delay: -2.9 },
  { x: 322, y: 232, r: 1.6, tone: 'cyan', dur: 5.9, delay: -1.5 },
  { x: 214, y: 330, r: 1.9, tone: 'turquoise', dur: 6.4, delay: -3.1 },
  { x: 342, y: 336, r: 2.3, tone: 'violet', dur: 5.2, delay: -0.7 },
  { x: 288, y: 196, r: 1.4, tone: 'blue', dur: 6.9, delay: -4.4 },
  { x: 272, y: 352, r: 1.8, tone: 'cyan', dur: 5.5, delay: -2.4 },
]

/* Central ECG heartbeat path through the globe. */
const HEARTBEAT_PATH =
  'M 128 280 H 226 L 239 268 L 251 292 L 263 234 L 278 320 L 292 264 L 304 280 H 330 L 342 270 L 352 290 L 364 250 L 376 280 H 432'

/* Horizontal data-flow waves extending from both sides of the globe. */
const WAVE_PATHS = [
  {
    d: 'M -24 140 C 70 78 150 190 280 150 C 402 114 472 184 584 128',
    color: 'url(#pgWaveCyan)',
    width: 1.8,
    dur: 8.5,
    delay: 0,
  },
  {
    d: 'M -24 426 C 82 372 160 466 280 408 C 402 350 474 456 584 400',
    color: 'url(#pgWaveViolet)',
    width: 1.5,
    dur: 11,
    delay: -3.2,
  },
  {
    d: 'M -24 478 C 90 442 172 512 280 462 C 402 408 474 500 584 448',
    color: 'url(#pgWaveTurquoise)',
    width: 1.3,
    dur: 13,
    delay: -5.4,
  },
]

export default function AuthHeroArt() {
  return (
    <div className="pg-auth-art">
      <svg
        viewBox="0 0 560 560"
        className="pg-auth-art-svg"
        aria-hidden="true"
        focusable="false"
      >
        <defs>
          <radialGradient id="pgHeroAmbient" cx="50%" cy="50%" r="50%">
            <stop offset="0%" className="pg-art-stop-ambient-1" />
            <stop offset="48%" className="pg-art-stop-ambient-2" />
            <stop offset="100%" className="pg-art-stop-ambient-3" />
          </radialGradient>
          <radialGradient id="pgGlobeFill" cx="42%" cy="36%" r="72%">
            <stop offset="0%" className="pg-art-stop-globe-1" />
            <stop offset="58%" className="pg-art-stop-globe-2" />
            <stop offset="100%" className="pg-art-stop-globe-3" />
          </radialGradient>
          <radialGradient id="pgGlobeCore" cx="50%" cy="50%" r="50%">
            <stop offset="0%" className="pg-art-stop-core-1" />
            <stop offset="55%" className="pg-art-stop-core-2" />
            <stop offset="100%" className="pg-art-stop-core-3" />
          </radialGradient>

          <linearGradient id="pgRingOuter" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" className="pg-art-stop-cyan" />
            <stop offset="55%" className="pg-art-stop-blue" />
            <stop offset="100%" className="pg-art-stop-violet" />
          </linearGradient>
          <linearGradient id="pgRingMiddle" x1="1" y1="0" x2="0" y2="1">
            <stop offset="0%" className="pg-art-stop-violet" />
            <stop offset="50%" className="pg-art-stop-blue" />
            <stop offset="100%" className="pg-art-stop-cyan" />
          </linearGradient>
          <linearGradient id="pgRingInner" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" className="pg-art-stop-turquoise" />
            <stop offset="100%" className="pg-art-stop-cyan" />
          </linearGradient>

          <linearGradient id="pgWaveCyan" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" className="pg-art-stop-blue" stopOpacity="0.05" />
            <stop offset="35%" className="pg-art-stop-cyan" stopOpacity="0.85" />
            <stop offset="70%" className="pg-art-stop-turquoise" stopOpacity="0.85" />
            <stop offset="100%" className="pg-art-stop-violet" stopOpacity="0.05" />
          </linearGradient>
          <linearGradient id="pgWaveViolet" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" className="pg-art-stop-cyan" stopOpacity="0.05" />
            <stop offset="40%" className="pg-art-stop-violet" stopOpacity="0.8" />
            <stop offset="75%" className="pg-art-stop-blue" stopOpacity="0.8" />
            <stop offset="100%" className="pg-art-stop-cyan" stopOpacity="0.05" />
          </linearGradient>
          <linearGradient id="pgWaveTurquoise" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" className="pg-art-stop-turquoise" stopOpacity="0.05" />
            <stop offset="45%" className="pg-art-stop-mint" stopOpacity="0.65" />
            <stop offset="80%" className="pg-art-stop-cyan" stopOpacity="0.65" />
            <stop offset="100%" className="pg-art-stop-turquoise" stopOpacity="0.05" />
          </linearGradient>

          <linearGradient id="pgHeartGrad" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" className="pg-art-stop-turquoise" />
            <stop offset="45%" className="pg-art-stop-cyan" />
            <stop offset="100%" className="pg-art-stop-blue" />
          </linearGradient>

          <filter id="pgHeroGlow" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="3" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
          <filter id="pgSoftGlow" x="-60%" y="-60%" width="220%" height="220%">
            <feGaussianBlur stdDeviation="1.8" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>

          <clipPath id="pgGlobeClip">
            <circle cx={CENTER} cy={CENTER} r={GLOBE_R} />
          </clipPath>
        </defs>

        {/* Ambient radial light behind the globe */}
        <circle cx={CENTER} cy={CENTER} r="262" fill="url(#pgHeroAmbient)" />
        <circle cx={CENTER} cy={CENTER} r="118" fill="url(#pgGlobeCore)" />

        {/* Rotating orbital rings (three independent rotations) */}
        <g className="pg-orbit pg-orbit-cw">
          <g transform={`rotate(-18 ${CENTER} ${CENTER})`}>
            <ellipse cx={CENTER} cy={CENTER} rx="250" ry="90" fill="none" stroke="url(#pgRingOuter)" strokeWidth="5" strokeOpacity="0.12" />
            <ellipse cx={CENTER} cy={CENTER} rx="250" ry="90" fill="none" stroke="url(#pgRingOuter)" strokeWidth="1.4" strokeDasharray="8 8" strokeOpacity="0.9" />
            <circle className="pg-art-node-halo" cx={CENTER + 250} cy={CENTER} r="10" />
            <circle className="pg-node pg-art-fill-cyan" cx={CENTER + 250} cy={CENTER} r="4.5" />
            <circle className="pg-node pg-art-fill-turquoise" style={{ animationDelay: '-1.6s' }} cx={CENTER - 250} cy={CENTER} r="3" />
          </g>
        </g>

        <g className="pg-orbit pg-orbit-ccw">
          <g transform={`rotate(30 ${CENTER} ${CENTER})`}>
            <ellipse cx={CENTER} cy={CENTER} rx="214" ry="74" fill="none" stroke="url(#pgRingMiddle)" strokeWidth="5" strokeOpacity="0.10" />
            <ellipse cx={CENTER} cy={CENTER} rx="214" ry="74" fill="none" stroke="url(#pgRingMiddle)" strokeWidth="1.3" strokeDasharray="2 8" strokeLinecap="round" strokeOpacity="0.9" />
            <circle className="pg-art-node-halo" cx={CENTER - 214} cy={CENTER} r="9" />
            <circle className="pg-node pg-art-fill-violet" style={{ animationDelay: '-0.8s' }} cx={CENTER - 214} cy={CENTER} r="4" />
            <circle className="pg-node pg-art-fill-blue" style={{ animationDelay: '-2.4s' }} cx={CENTER + 214} cy={CENTER} r="2.6" />
          </g>
        </g>

        <g className="pg-orbit pg-orbit-slow">
          <g transform={`rotate(-54 ${CENTER} ${CENTER})`}>
            <ellipse cx={CENTER} cy={CENTER} rx="178" ry="58" fill="none" stroke="url(#pgRingInner)" strokeWidth="4.5" strokeOpacity="0.10" />
            <ellipse cx={CENTER} cy={CENTER} rx="178" ry="58" fill="none" stroke="url(#pgRingInner)" strokeWidth="1.2" strokeDasharray="12 7" strokeOpacity="0.85" />
            <circle className="pg-art-node-halo" cx={CENTER + 178} cy={CENTER} r="8" />
            <circle className="pg-node pg-art-fill-turquoise" style={{ animationDelay: '-1.1s' }} cx={CENTER + 178} cy={CENTER} r="3.6" />
            <circle className="pg-node pg-art-fill-cyan" style={{ animationDelay: '-2.9s' }} cx={CENTER - 178} cy={CENTER} r="2.8" />
          </g>
        </g>

        {/* Central sphere body */}
        <circle className="pg-art-globe-halo" cx={CENTER} cy={CENTER} r={GLOBE_R + 6} fill="none" strokeWidth="8" />
        <circle className="pg-art-globe-outline" cx={CENTER} cy={CENTER} r={GLOBE_R} fill="url(#pgGlobeFill)" strokeWidth="1.4" />

        {/* Spherical mesh clipped to the globe */}
        <g clipPath="url(#pgGlobeClip)">
          {LATITUDES.map((line, i) => (
            <ellipse
              key={`lat-${i}`}
              className="pg-art-mesh"
              cx={CENTER}
              cy={line.cy}
              rx={line.rx}
              ry={line.ry}
              fill="none"
              strokeWidth="1"
            />
          ))}
          {LONGITUDES.map((line, i) => (
            <ellipse
              key={`lon-${i}`}
              className={i % 2 === 0 ? 'pg-art-mesh' : 'pg-art-mesh-violet'}
              cx={CENTER}
              cy={CENTER}
              rx={line.rx}
              ry={GLOBE_R}
              fill="none"
              strokeWidth="1"
            />
          ))}
          <line className="pg-art-mesh" x1={CENTER} y1={CENTER - GLOBE_R} x2={CENTER} y2={CENTER + GLOBE_R} strokeWidth="1" />
          {/* Tilted great-circle meridians */}
          <ellipse className="pg-art-mesh-blue" cx={CENTER} cy={CENTER} rx={GLOBE_R} ry="58" fill="none" strokeWidth="1" transform={`rotate(32 ${CENTER} ${CENTER})`} />
          <ellipse className="pg-art-mesh-violet" cx={CENTER} cy={CENTER} rx={GLOBE_R} ry="58" fill="none" strokeWidth="1" transform={`rotate(-32 ${CENTER} ${CENTER})`} />

          {/* Network mesh links */}
          {MESH_LINKS.map(([a, b], i) => (
            <line
              key={`mesh-${i}`}
              className={`pg-art-link pg-art-link-${i % 3}`}
              x1={MESH_NODES[a].x}
              y1={MESH_NODES[a].y}
              x2={MESH_NODES[b].x}
              y2={MESH_NODES[b].y}
              strokeWidth="0.9"
            />
          ))}
          {MESH_NODES.map((node, i) => (
            <g key={`mnode-${i}`}>
              <circle className="pg-art-node-halo" cx={node.x} cy={node.y} r="5.5" />
              <circle
                className={`pg-node pg-art-fill-${MESH_NODE_TONES[i % 4]}`}
                style={{ animationDelay: `${-(i * 0.37).toFixed(2)}s`, animationDuration: `${(3.2 + (i % 4) * 0.5).toFixed(1)}s` }}
                cx={node.x}
                cy={node.y}
                r={i % 4 === 0 ? 3 : 2}
              />
            </g>
          ))}
        </g>

        {/* Flowing network waves across the panel */}
        <g>
          {WAVE_PATHS.map((wave, i) => (
            <g key={`wave-${i}`}>
              <path className="pg-art-wave-base" d={wave.d} fill="none" stroke={wave.color} strokeWidth={wave.width} />
              <path
                className="pg-wave"
                d={wave.d}
                fill="none"
                stroke={wave.color}
                strokeWidth={wave.width}
                strokeLinecap="round"
                strokeDasharray="22 126"
                style={{ animationDuration: `${wave.dur}s`, animationDelay: `${wave.delay}s` }}
              />
            </g>
          ))}
          {/* Small light points travelling along the primary wave */}
          <circle className="pg-wave-dot pg-art-fill-turquoise" r="3.2" filter="url(#pgSoftGlow)" style={{ animationDuration: '8s' }} />
          <circle className="pg-wave-dot pg-wave-dot-alt pg-art-fill-violet" r="2.4" filter="url(#pgSoftGlow)" style={{ animationDuration: '12s', animationDelay: '-4s' }} />
        </g>

        {/* Central heartbeat waveform: static glowing trace + travelling light sweep */}
        <g>
          <path className="pg-art-heart-base pg-art-stroke-cyan" d={HEARTBEAT_PATH} fill="none" strokeWidth="8" strokeLinecap="round" strokeLinejoin="round" />
          <path
            d={HEARTBEAT_PATH}
            fill="none"
            stroke="url(#pgHeartGrad)"
            strokeWidth="2.6"
            strokeLinecap="round"
            strokeLinejoin="round"
            filter="url(#pgHeroGlow)"
            pathLength="720"
          />
          <path
            className="pg-heartbeat-sweep pg-art-stroke-sweep"
            d={HEARTBEAT_PATH}
            fill="none"
            strokeWidth="3.2"
            strokeLinecap="round"
            strokeLinejoin="round"
            pathLength="720"
            strokeDasharray="90 630"
          />
          <circle r="4" className="pg-heartbeat-dot pg-art-fill-sweep" filter="url(#pgSoftGlow)" />
        </g>

        {/* Pulsing particles scattered around and within the globe */}
        <g>
          {PARTICLES.map((p, i) => (
            <circle
              key={`particle-${i}`}
              className={`pg-particle pg-art-fill-${p.tone}`}
              cx={p.x}
              cy={p.y}
              r={p.r}
              style={{ animationDuration: `${p.dur}s`, animationDelay: `${p.delay}s` }}
            />
          ))}
        </g>
      </svg>

      {/* Floating operational badges (decorative, explicitly illustrative) */}
      <div className="pg-auth-badges" aria-hidden="true">
        <div className="pg-auth-badge pg-auth-badge-a" style={{ animationDuration: '6.4s' }}>
          <Radar className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Predictive AIOps</span>
        </div>
        <div className="pg-auth-badge pg-auth-badge-b" style={{ animationDuration: '7.2s', animationDelay: '-1.6s' }}>
          <Activity className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Telemetry Core</span>
        </div>
        <div className="pg-auth-badge pg-auth-badge-c" style={{ animationDuration: '6.8s', animationDelay: '-2.4s' }}>
          <HeartPulse className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Endpoint Health</span>
        </div>
        <div className="pg-auth-badge pg-auth-badge-d" style={{ animationDuration: '7.6s', animationDelay: '-3.2s' }}>
          <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Auto-Remediation</span>
        </div>
      </div>
    </div>
  )
}
