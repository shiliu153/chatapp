import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

// 工作目录固定是 web/(与 fonts.spec.ts 同理)。
const WEB_ROOT = process.cwd()
const WEB_PUBLIC = resolve(WEB_ROOT, 'public')
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])

function publicFile(href: string): string {
  // 只认站点根路径 —— 图标必须是本地文件,不能是外链(外链加载失败又会退回地球图标)。
  expect(href.startsWith('/')).toBe(true)
  return resolve(WEB_PUBLIC, href.replace(/^\/+/, ''))
}

function pngSize(buf: Buffer): { width: number; height: number } {
  expect(buf.subarray(0, 8).equals(PNG_SIGNATURE)).toBe(true)
  expect(buf.subarray(12, 16).toString('ascii')).toBe('IHDR')
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) }
}

function iconLinks(html: string): Array<{ href: string; type: string }> {
  return [...html.matchAll(/<link\b[^>]*\brel=["']icon["'][^>]*>/g)].map((m) => {
    const tag = m[0]
    const attr = (name: string) => tag.match(new RegExp(`\\b${name}=["']([^"']+)["']`))?.[1] ?? ''
    return { href: attr('href'), type: attr('type') }
  })
}

describe('站点 favicon:浏览器标签页图标', () => {
  const html = readFileSync(resolve(WEB_ROOT, 'index.html'), 'utf8')
  const links = iconLinks(html)

  it('index.html 有指向本地的 <link rel="icon">(不能缺失、不能外链)', () => {
    expect(links.length).toBeGreaterThan(0)
    for (const link of links) {
      expect(link.href).toMatch(/^\/favicon\.(png|ico)$/)
      expect(existsSync(publicFile(link.href))).toBe(true)
    }
  })

  it('声明的 64×64 PNG 图标存在且是合法正方形 PNG', () => {
    const png = links.find((l) => l.href === '/favicon.png')
    expect(png?.type).toBe('image/png')
    const buf = readFileSync(publicFile('/favicon.png'))
    expect(buf.length).toBeGreaterThan(1024)
    const { width, height } = pngSize(buf)
    expect(width).toBe(64)
    expect(height).toBe(64)
  })

  it('favicon.ico 存在且含 16/32/48/64 多尺寸帧', () => {
    expect(links.some((l) => l.href === '/favicon.ico')).toBe(true)
    const buf = readFileSync(publicFile('/favicon.ico'))
    expect(buf.length).toBeGreaterThan(1024)
    // ICONDIR: reserved(2) + type(2)=1 + count(2)
    expect(buf.readUInt16LE(0)).toBe(0)
    expect(buf.readUInt16LE(2)).toBe(1)
    const count = buf.readUInt16LE(4)
    expect(count).toBeGreaterThanOrEqual(3)
    const sizes = new Set<number>()
    for (let i = 0; i < count; i += 1) {
      sizes.add(buf.readUInt8(6 + i * 16) || 256)
    }
    expect(sizes).toEqual(new Set([16, 32, 48, 64]))
  })

  it('brand-mark 来源图仍在(生成 favicon 用的那份,不能被删)', () => {
    expect(existsSync(resolve(WEB_ROOT, 'src/assets/brand-mark.png'))).toBe(true)
  })
})
