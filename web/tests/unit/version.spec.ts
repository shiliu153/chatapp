import { describe, expect, it } from 'vitest'
import { isNewerVersion, isOutdated, versionParts } from '@/features/app/version'

/**
 * 版本判定:启动护栏(`isOutdated`)与关于页「检查更新」(`isNewerVersion`)共用
 * `features/app/version.ts` 这一份逐段比较实现,所以两组用例放在同一个 spec 里。
 *
 * 钉住的是**按数字段比较**这件事:按字符串比 ``1.0.9 > 1.0.15`` 会让「已是最新」
 * 和「有新版本」长期显示反,而人肉点是看不出来的。
 */

/**
 * 启动护栏:`main.ts` 拿 `min_app_version` 判定「更新才能继续用」。
 *
 * 这四条是本次重构前就有的既有断言 —— `isOutdated` 改成委托 `isNewerVersion`
 * 之后必须原样通过,否则说明委托把护栏的语义改掉了(护栏写反是全站打不开)。
 */
describe('isOutdated:启动版本护栏', () => {
  it('按三段数字比较', () => {
    expect(isOutdated('1.0.0', '1.1.0')).toBe(true)
    expect(isOutdated('1.1.0', '1.1.0')).toBe(false)
    expect(isOutdated('1.10.0', '1.2.0')).toBe(false)
    expect(isOutdated('2.0', '1.9.9')).toBe(false)
  })

  it('最低要求带 +build 时按剥掉后比较(1.0.9 低于 1.0.15+16)', () => {
    expect(isOutdated('1.0.9', '1.0.15+16')).toBe(true)
    expect(isOutdated('1.0.15+16', '1.0.15')).toBe(false)
  })
})

/** 关于页「检查更新」的版本判定。 */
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
