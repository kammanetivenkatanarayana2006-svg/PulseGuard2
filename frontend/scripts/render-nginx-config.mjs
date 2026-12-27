// Render the nginx config with a restrictive, build-time CSP connect-src.
//
// The frontend Docker build receives the public API base URL as the
// VITE_API_BASE_URL build argument (the same value compiled into the Vite
// bundle). Deriving the CSP source from that exact value keeps the policy
// aligned with the API the browser actually calls, instead of allowing
// every http(s) destination.
//
// Rules:
// - Empty or a same-origin path ("/api") -> connect-src 'self' only.
// - Absolute URL -> scheme://host[:port] origin of VITE_API_BASE_URL.
// - Plain http is allowed only for loopback hosts (local Docker builds).
// - Wildcards, credentials, whitespace, quotes, semicolons, and other
//   characters that could inject additional CSP directives are rejected.

import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const CSP_PLACEHOLDER = '__PULSEGUARD_CONNECT_SRC__'

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const FORBIDDEN_INPUT = /[\s;'",\\]/

function invalid(message) {
  return new Error(`Invalid VITE_API_BASE_URL for CSP generation: ${message}`)
}

export function buildConnectSrc(apiBaseUrl = '') {
  const raw = String(apiBaseUrl ?? '').trim()
  if (!raw) {
    return "'self'"
  }
  if (raw.includes('*')) {
    throw invalid('wildcards are not allowed')
  }
  if (FORBIDDEN_INPUT.test(raw)) {
    throw invalid('whitespace, quotes, commas, backslashes or semicolons are not allowed')
  }
  if (raw.startsWith('/')) {
    if (raw.startsWith('//')) {
      throw invalid('protocol-relative URLs are not allowed')
    }
    return "'self'"
  }

  let parsed
  try {
    parsed = new URL(raw)
  } catch {
    throw invalid('must be an absolute http(s) URL or a same-origin path')
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    throw invalid('only https and http URLs are supported')
  }
  if (parsed.username || parsed.password) {
    throw invalid('embedded credentials are not allowed')
  }
  if (!parsed.hostname) {
    throw invalid('hostname is required')
  }
  if (parsed.search || parsed.hash) {
    throw invalid('query strings and fragments are not allowed')
  }
  if (parsed.protocol === 'http:') {
    const host = parsed.hostname.toLowerCase()
    if (!LOOPBACK_HOSTS.has(host)) {
      throw invalid('plaintext http is only allowed for loopback hosts')
    }
  }
  return `'self' ${parsed.origin}`
}

export function renderNginxConfig(template, apiBaseUrl = '') {
  if (!template.includes(CSP_PLACEHOLDER)) {
    throw new Error(`nginx template is missing the ${CSP_PLACEHOLDER} placeholder`)
  }
  const connectSrc = buildConnectSrc(apiBaseUrl)
  return template.split(CSP_PLACEHOLDER).join(connectSrc)
}

const isMain =
  process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)

if (isMain) {
  const apiBaseUrl = process.argv[2] ?? ''
  const outputPath = process.argv[3] ?? ''
  const scriptDirectory = dirname(fileURLToPath(import.meta.url))
  const templatePath = resolve(scriptDirectory, '..', 'nginx.conf')
  try {
    const template = readFileSync(templatePath, 'utf8')
    const rendered = renderNginxConfig(template, apiBaseUrl)
    if (outputPath) {
      writeFileSync(resolve(process.cwd(), outputPath), rendered, 'utf8')
    } else {
      process.stdout.write(rendered)
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : 'unknown error'
    process.stderr.write(`${message}\n`)
    process.exit(1)
  }
}
