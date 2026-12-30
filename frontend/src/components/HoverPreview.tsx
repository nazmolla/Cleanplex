import { useState, type ReactNode } from 'react'
import { useT } from '../i18n'

interface Props {
  /** The segment's hover_url; empty until the overnight job has rendered it (#114). */
  src?: string
  /** Externally force playback (e.g., tap toggle on touch devices without hover). */
  playing?: boolean
  className?: string
  /** How the clip fills the box; match the still under it so the two line up. */
  fit?: 'cover' | 'contain'
  children: ReactNode
}

/**
 * Thumbnail box that plays the segment's hover preview over the still while the
 * pointer is on it (or while `playing` is toggled on for mobile/touch). The preview
 * is a short silent MP4 that loops, so it behaves like a GIF at a fraction of the
 * size. The <video> exists only while active: nothing is downloaded for rows nobody
 * interacts with, and stopping unmounts playback.
 */
export default function HoverPreview({ src, playing = false, className = '', fit = 'cover', children }: Props) {
  const { t } = useT()
  const [hovered, setHovered] = useState(false)
  const active = hovered || playing
  return (
    <div
      className={`relative ${className}`}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
    >
      {children}
      {active && src && (
        <video
          src={src}
          autoPlay
          muted
          loop
          playsInline
          aria-label={t('hover_preview_aria')}
          className={`absolute inset-0 w-full h-full bg-black pointer-events-none ${fit === 'contain' ? 'object-contain' : 'object-cover'}`}
        />
      )}
    </div>
  )
}
