/**
 * 协议同意状态。
 * 与 App 的 legalVersion 语义一致:改文案时把 LEGAL_VERSION +1,启动弹窗会重新出现一次。
 *
 * 5(issue 802):用户协议「请妥善保管手机号与验证码」改 PIN 口径、隐私正文「交给短信服务商
 * 用于发送验证码」改为手机号只保存在我方服务器,与 App 的 `legalVersion = 5` 同一次升版 ——
 * 老用户已同意的是旧版本,必须再看一次新正文。
 * 4(报告 S9 · Web 侧):隐私正文新增「四、AI 搭子与模型供应商」一节并改写「三、信息共享」。
 * 6(2026-12-17):产品更名「好巧 / HeyChance」,两份正文的「交友 Chat」→「好巧」,与 App 的
 * `legalVersion = 6` 同一次升版。
 */
export const LEGAL_VERSION = 6

const AGREED_KEY = 'hb.legalAgreed'

/** 是否已同意「当前版本」的协议。 */
export function isAgreed(): boolean {
  return localStorage.getItem(AGREED_KEY) === String(LEGAL_VERSION)
}

/** 记录已同意当前版本。 */
export function markAgreed(): void {
  localStorage.setItem(AGREED_KEY, String(LEGAL_VERSION))
}
