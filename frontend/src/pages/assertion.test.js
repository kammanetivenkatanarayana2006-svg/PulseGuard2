import { describe, expect, it } from 'vitest'
import { buildAssertionPayload, validateAssertion } from './MonitorFormPage'

describe('assertion payload (backend null semantics)', () => {
  it('omits assertions on create when none selected', () => {
    expect(buildAssertionPayload({ assertionType: '', editing: false, existingType: null })).toEqual({})
  })

  it('sends keyword / json shapes on create', () => {
    expect(buildAssertionPayload({ assertionType: 'keyword', keyword: 'ok', editing: false })).toEqual({ assertion_type: 'keyword', expected_keyword: 'ok' })
    expect(buildAssertionPayload({ assertionType: 'json', jsonPath: 'data.ok', jsonValue: 'true', editing: false })).toEqual({ assertion_type: 'json', expected_json_path: 'data.ok', expected_json_value: 'true' })
  })

  it('explicitly nulls all assertion fields to clear on edit', () => {
    expect(buildAssertionPayload({ assertionType: '', editing: true, existingType: 'keyword' })).toEqual({
      assertion_type: null, expected_keyword: null, expected_json_path: null, expected_json_value: null,
    })
  })

  it('nulls irrelevant fields when switching type on edit', () => {
    const p = buildAssertionPayload({ assertionType: 'keyword', keyword: 'ok', editing: true, existingType: 'json' })
    expect(p.expected_json_path).toBeNull()
    expect(p.expected_json_value).toBeNull()
    expect(p.assertion_type).toBe('keyword')
  })

  it('validates keyword and json path/value', () => {
    expect(validateAssertion({ assertionType: '' })).toBeNull()
    expect(validateAssertion({ assertionType: 'keyword', keyword: '' })).toMatch(/keyword/i)
    expect(validateAssertion({ assertionType: 'json', jsonPath: 'bad path!', jsonValue: 'x' })).toMatch(/JSON path/)
    expect(validateAssertion({ assertionType: 'json', jsonPath: 'data.items.0.id', jsonValue: '' })).toMatch(/expected JSON value/i)
    expect(validateAssertion({ assertionType: 'json', jsonPath: 'data.ok', jsonValue: 'true' })).toBeNull()
  })
})
