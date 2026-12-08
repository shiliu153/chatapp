import { describe, expect, it } from 'vitest'
import { isNewerVersion, versionParts } from '@/features/settings/version'

/**
 * 关于页「检查更新」的版本判定。
 *
 * 钉住的是**按数字段比较**这件事:按字符串比 ``1.0.9 > 1.0.15`` 会让「已是最新」
 * 和「有新版本」长期显示反,而人肉点是看不出来的。
 */
describe('isNewerVersion:关于页检查更新的版本判定', () => {
  it('分段解析:忽略 +build,缺省段补 0,解析不出来的段当 0', () => {
    expect(versionParts('1.0.15+16')).toEqual([1, 0, 15])
    expect(versionParts('1.0')).toEqual([1, 0, 0])
    expect(versionParts('2.x.3')).toEqual([2, 0, 3])
  })

  it('逐段按数字比较(1.0.9 不比 1.0.15 新)', () => {
    expect(isNewerVersion('1.0.9', '1.0.15')).toBe(false)
    expect(isNewerVersion('1.0.15', '1.0.9')).toBe(true)
  })

  it('相等或更旧都是「没有新版本」', () => {
    expect(isNewerVersion('1.0.15', '1.0.15+16')).toBe(false)
    expect(isNewerVersion('1.0.14', '1.0.15')).toBe(false)
  })

  it('次版本 / 主版本升级也算新版本', () => {
    expect(isNewerVersion('1.1.0', '1.0.15')).toBe(true)
    expect(isNewerVersion('2.0.0', '1.99.99')).toBe(true)
  })
})
