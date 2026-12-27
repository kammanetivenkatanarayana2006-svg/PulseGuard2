import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import OtpInput from './OtpInput'

describe('OtpInput', () => {
  it('auto-advances, navigates back on Backspace, and supports paste', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    const Harness = () => {
      const [value, setValue] = useState('')
      return <OtpInput value={value} onChange={(v) => { setValue(v); onChange(v) }} />
    }
    render(<Harness />)
    const boxes = screen.getAllByLabelText(/Digit \d of 6/)
    expect(boxes).toHaveLength(6)

    await user.click(boxes[0])
    await user.keyboard('1')
    expect(onChange).toHaveBeenLastCalledWith('1')
    expect(boxes[1]).toHaveFocus()

    await user.keyboard('2')
    expect(onChange).toHaveBeenLastCalledWith('12')

    // Paste a full code into the first box.
    await user.click(boxes[0])
    await user.paste('345678')
    expect(onChange).toHaveBeenLastCalledWith('345678')

    // Non-digits are ignored.
    onChange.mockClear()
    await user.keyboard('a')
    expect(onChange).not.toHaveBeenCalled()
  })

  it('moves to previous box on Backspace when current box is empty', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<OtpInput value="12" onChange={onChange} />)
    const boxes = screen.getAllByLabelText(/Digit \d of 6/)
    await user.click(boxes[2])
    await user.keyboard('{Backspace}')
    expect(boxes[1]).toHaveFocus()
    expect(onChange).toHaveBeenLastCalledWith('1')
  })
})
