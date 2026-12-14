import { describe, expect, it } from 'vitest'
import { kickNotice, readKickReason } from '@/im/kick-reason'

/**
 * `kicked` 帧 reason → 文案映射(#789)。
 *
 * 两个必须钉住的点:
 * 1. 四个服务端合法值各出各的文案(`multi_device` 的文案与改动前逐字一致);
 * 2. **未知值回落「账号已在其他设备登录」**,不空白、不崩 —— 服务端将来加新 reason
 *    时老客户端只难看一点,而不会把用户晾在一个没有文字的遮罩里。
 */
describe('kick-reason', () => {
  it('readKickReason:四个合法值原样透传,其余归一成 unknown', () => {
    for (const reason of ['multi_device', 'banned', 'deleted', 'revoked'] as const) {
      expect(readKickReason(reason)).toBe(reason)
    }
    for (const raw of ['whatever', '', 'kicked', 'multiAccount', null, undefined, 42]) {
      expect(readKickReason(raw)).toBe('unknown')
    }
  })

  it('kickNotice:multi_device 就是改动前那句通用文案(旧值不回归)', () => {
    const notice = kickNotice('multi_device')
    expect(notice.title).toBe('账号已在其他设备登录')
    expect(notice.desc).toContain('同一账号只能在一台设备上使用')
  })

  it('kickNotice:封禁 / 注销 / 退出所有设备各有自己的文案', () => {
    expect(kickNotice('banned').title).toBe('账号已被封禁')
    expect(kickNotice('deleted').title).toBe('账号已注销')
    expect(kickNotice('revoked').title).toBe('你已退出所有设备')
    const titles = new Set(
      (['multi_device', 'banned', 'deleted', 'revoked'] as const).map(
        (reason) => kickNotice(reason).title,
      ),
    )
    expect(titles.size).toBe(4)
  })

  it('kickNotice:未知 reason / 缺省一律回落通用文案,不空白', () => {
    for (const reason of ['unknown', 'sigExpired', 'restApi', undefined] as const) {
      expect(kickNotice(reason).title).toBe('账号已在其他设备登录')
      expect(kickNotice(reason).desc.length).toBeGreaterThan(0)
    }
  })
})
