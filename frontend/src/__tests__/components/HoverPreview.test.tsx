import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import HoverPreview from '../../components/HoverPreview'

describe('HoverPreview (#114)', () => {
  it('plays the preview only while hovered', () => {
    render(<HoverPreview src="/api/segments/7/hover"><img alt="Flagged frame" /></HoverPreview>)
    const box = screen.getByAltText('Flagged frame').parentElement!
    expect(screen.queryByLabelText('Segment preview')).not.toBeInTheDocument()

    fireEvent.mouseEnter(box)
    const video = screen.getByLabelText('Segment preview') as HTMLVideoElement
    expect(video.getAttribute('src')).toBe('/api/segments/7/hover')
    expect(video.muted).toBe(true)
    expect(video.loop).toBe(true)

    fireEvent.mouseLeave(box)
    expect(screen.queryByLabelText('Segment preview')).not.toBeInTheDocument()
  })

  it('keeps the still when the preview is not rendered yet', () => {
    render(<HoverPreview src=""><img alt="Flagged frame" /></HoverPreview>)
    fireEvent.mouseEnter(screen.getByAltText('Flagged frame').parentElement!)
    expect(screen.queryByLabelText('Segment preview')).not.toBeInTheDocument()
  })

  it('plays the preview without hover when playing prop is true (mobile toggle)', () => {
    const { rerender } = render(
      <HoverPreview src="/api/segments/7/hover" playing={true}><img alt="Flagged frame" /></HoverPreview>,
    )
    expect(screen.getByLabelText('Segment preview')).toBeInTheDocument()

    rerender(<HoverPreview src="/api/segments/7/hover" playing={false}><img alt="Flagged frame" /></HoverPreview>)
    expect(screen.queryByLabelText('Segment preview')).not.toBeInTheDocument()
  })
})
