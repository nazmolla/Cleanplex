import { readFileSync } from 'node:fs'
import { describe, it, expect } from 'vitest'

describe('branding assets', () => {
  it('uses the Cleanplex title and favicon', () => {
    const html = readFileSync('index.html', 'utf8')
    expect(html).toContain('<title>Cleanplex</title>')
    expect(html).not.toMatch(/hayaa/i)
  })

  it('ships valid icons at the expected sizes', () => {
    for (const [path, size] of [['src/assets/cleanplex-icon-64.png', 64], ['src/assets/cleanplex-icon-180.png', 180]] as const) {
      const png = readFileSync(path)
      expect(png.subarray(0, 8)).toEqual(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))
      expect(png.readUInt32BE(16)).toBe(size)
      expect(png.readUInt32BE(20)).toBe(size)
    }
  })
})
