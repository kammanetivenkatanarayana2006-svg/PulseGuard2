import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'
import {
  CSP_PLACEHOLDER,
  buildConnectSrc,
  renderNginxConfig,
} from '../../scripts/render-nginx-config.mjs'

const template = readFileSync(resolve(process.cwd(), 'nginx.conf'), 'utf8')

describe('production CSP generation', () => {
  it('restricts connect-src to self when no API base URL is configured', () => {
    expect(buildConnectSrc('')).toBe("'self'")
    expect(buildConnectSrc('   ')).toBe("'self'")
    expect(buildConnectSrc('/api')).toBe("'self'")
  })

  it('allows only the exact configured https API origin', () => {
    expect(buildConnectSrc('https://api.example.com')).toBe(
      "'self' https://api.example.com",
    )
    expect(buildConnectSrc('https://api.example.com/')).toBe(
      "'self' https://api.example.com",
    )
    expect(buildConnectSrc('https://api.example.com/v1')).toBe(
      "'self' https://api.example.com",
    )
    expect(buildConnectSrc('https://api.example.com:8443/base')).toBe(
      "'self' https://api.example.com:8443",
    )
  })

  it('permits plaintext http only for loopback development hosts', () => {
    expect(buildConnectSrc('http://127.0.0.1:8000')).toBe(
      "'self' http://127.0.0.1:8000",
    )
    expect(buildConnectSrc('http://localhost:5173')).toBe(
      "'self' http://localhost:5173",
    )
    expect(buildConnectSrc('http://[::1]:8000')).toBe(
      "'self' http://[::1]:8000",
    )
    expect(() => buildConnectSrc('http://api.example.com')).toThrow()
    expect(() => buildConnectSrc('http://10.0.0.5:8000')).toThrow()
  })

  it('rejects wildcards, credentials, and CSP injection attempts', () => {
    for (const value of [
      '*',
      'https://*.example.com',
      'https://api.example.com; script-src *',
      'https://api.example.com\' unsafe-inline',
      'https://user:pass@api.example.com',
      'https://api.example.com/path?next=1',
      'https://api.example.com/#fragment',
      'javascript:alert(1)',
      '//api.example.com',
      'https://api.example.com extra',
    ]) {
      expect(() => buildConnectSrc(value), value).toThrow()
    }
  })

  it('renders the template without the broad http/https fallback', () => {
    const rendered = renderNginxConfig(template, 'https://api.example.com')
    expect(rendered).not.toContain(CSP_PLACEHOLDER)
    expect(rendered).not.toMatch(/connect-src[^;]*https:\s+http:/)
    expect(rendered.match(/connect-src 'self' https:\/\/api\.example\.com;/g)).toHaveLength(3)
    // Other hardening headers and asset directives remain intact.
    expect(rendered).toContain('X-Content-Type-Options "nosniff"')
    expect(rendered).toContain('X-Frame-Options "DENY"')
    expect(rendered).toContain('Strict-Transport-Security "max-age=31536000; includeSubDomains"')
    expect(rendered).toContain("script-src 'self'")
    expect(rendered).toContain("style-src 'self' 'unsafe-inline'")
    expect(rendered).toContain('frame-ancestors \'none\'')
  })

  it('renders a self-only policy for same-origin or local builds', () => {
    const rendered = renderNginxConfig(template, 'http://127.0.0.1:8000')
    expect(rendered).not.toContain(CSP_PLACEHOLDER)
    expect(rendered.match(/connect-src 'self' http:\/\/127\.0\.0\.1:8000;/g)).toHaveLength(3)
    const selfOnly = renderNginxConfig(template, '')
    expect(selfOnly.match(/connect-src 'self';/g)).toHaveLength(3)
  })

  it('keeps the local frontend .env.example origin compatible with the CSP', () => {
    const envExample = readFileSync(resolve(process.cwd(), '.env.example'), 'utf8')
    const match = envExample.match(/^VITE_API_BASE_URL=(.+)$/m)
    expect(match?.[1].trim()).toBe('http://127.0.0.1:8000')
    const rendered = renderNginxConfig(template, match[1].trim())
    expect(rendered).toContain("connect-src 'self' http://127.0.0.1:8000;")
  })

  it('keeps the Render Blueprint CSP, SPA rewrite, and service config aligned', () => {
    const blueprint = readFileSync(resolve(process.cwd(), '..', 'render.yaml'), 'utf8')
    const apiBase = blueprint.match(/key: VITE_API_BASE_URL\s+value: (\S+)/)?.[1]
    expect(apiBase).toBe('https://pulseguard-api.onrender.com')

    const cspValue = blueprint.match(/name: Content-Security-Policy\s+value: "([^"]+)"/)?.[1]
    expect(cspValue).toBeTruthy()
    expect(cspValue).toContain(`connect-src ${buildConnectSrc(apiBase)};`)
    expect(cspValue).not.toMatch(/connect-src[^;]*(https:(\s|;)|http:)/)
    expect(cspValue).not.toContain('__PULSEGUARD_CONNECT_SRC__')

    const nginxCsp = renderNginxConfig(template, apiBase).match(
      /Content-Security-Policy "([^"]+)"/,
    )?.[1]
    expect(cspValue).toBe(nginxCsp)

    expect(blueprint).toContain('source: /*')
    expect(blueprint).toContain('destination: /index.html')
    expect(blueprint).toMatch(/name: pulseguard-api[\s\S]*plan: 0\.5c-512mb/)
    expect(blueprint).toContain('healthCheckPath: /readyz')
    expect(blueprint).toMatch(/name: pulseguard-web[\s\S]*runtime: static/)
    expect(blueprint).toMatch(/key: MONGODB_URI\s+sync: false/)
    expect(blueprint).toMatch(/key: SYSTEM_SMTP_PASSWORD\s+sync: false/)
    expect(blueprint).not.toMatch(/plan: free/)
  })
})
