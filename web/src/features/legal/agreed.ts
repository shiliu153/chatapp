/**
 * 协议同意状态。
 * 与 App 的 legalVersion 语义一致:改文案时把 LEGAL_VERSION +1,启动弹窗会重新出现一次。
 *
 * 4(报告 S9 · Web 侧):隐私正文新增「四、AI 搭子与模型供应商」一节并改写「三、信息共享」,
 * 与 App 的 `legalVersion = 4` 同一次升版 —— 老用户已同意的是旧版本,必须再看一次新正文。
 */
export const LEGAL_VERSION = 4

const AGREED_KEY = 'hb.legalAgreed'

/** 是否已同意「当前版本」的协议。 */
export function isAgreed(): boolean {
  return localStorage.getItem(AGREED_KEY) === String(LEGAL_VERSION)
}

/** 记录已同意当前版本。 */
export function markAgreed(): void {
  localStorage.setItem(AGREED_KEY, String(LEGAL_VERSION))
}
