import type { KickNotice, KickReason } from './types'

/**
 * 服务端 `kicked` 帧的合法 reason 值(与 imserver `frames.h::is_legal_kick_reason`、
 * `imserver/tests/fixtures/ws/server_to_client.json` 是同一份跨栈契约)。
 *
 * 改这个集合必须四端同一次改动内一起改;客户端**不认识的任何值**都按通用文案处理
 * (前向兼容),所以服务端加新 reason 不会让老客户端显示空白。
 */
const SERVER_KICK_REASONS = ['multi_device', 'banned', 'deleted', 'revoked'] as const

/**
 * 通用文案 = 「账号已在其他设备登录」(与 issue 789 改动前逐字一致)。
 *
 * 三个本地原因(`sigExpired` / `restApi` / `unknown`)都复用它:它们此前也走这句,
 * 本单只负责把**服务端给的 reason** 读进来,不改这些路径的既有文案。
 */
const GENERIC_NOTICE: KickNotice = {
  title: '账号已在其他设备登录',
  desc: '为保障账号安全,同一账号只能在一台设备上使用。当前设备已退出,请重新登录。',
}

/** reason → 全屏提示文案。四个服务端值各出各的,其余一律回落到 {@link GENERIC_NOTICE}。 */
const NOTICES: Record<KickReason, KickNotice> = {
  multi_device: GENERIC_NOTICE,
  banned: { title: '账号已被封禁', desc: '该账号已被封禁,如有疑问请联系客服。' },
  deleted: { title: '账号已注销', desc: '该账号已注销,无法继续使用。' },
  revoked: { title: '你已退出所有设备', desc: '该账号已在全部设备上退出登录,请重新登录。' },
  sigExpired: GENERIC_NOTICE,
  restApi: GENERIC_NOTICE,
  unknown: GENERIC_NOTICE,
}

/**
 * 把 `kicked` 帧里的 `data.reason` 读成 {@link KickReason}。
 *
 * 未知值 / 缺字段 / 类型不对一律变成 `unknown`(等价于 `multi_device` 文案,但**不**走
 * 「同端多标签互顶」那条不清凭证的分流 —— 新 reason 多半是服务端要真的把这台设备踢掉)。
 *
 * @param raw `kicked` 帧的 `data.reason`(未经校验的 unknown)
 * @returns 归一化后的下线原因
 */
export function readKickReason(raw: unknown): KickReason {
  if (typeof raw === 'string' && (SERVER_KICK_REASONS as readonly string[]).includes(raw)) {
    return raw as KickReason
  }
  return 'unknown'
}

/**
 * 下线原因对应的全屏提示文案。
 *
 * @param reason 归一化后的下线原因;缺省(HTTP 层 401 顶号)按通用文案
 * @returns 遮罩标题与说明
 */
export function kickNotice(reason: KickReason | undefined): KickNotice {
  return NOTICES[reason ?? 'unknown']
}
