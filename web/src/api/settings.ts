import { http } from './http'
import type { AppConfig } from './types'

/** 反馈类型,与后端 FeedbackType 一一对应(feedback.md)。 */
export type FeedbackType = 'feature' | 'bug' | 'account' | 'other'

export interface FeedbackPayload {
  type: FeedbackType
  content: string
  contact?: string
}

/** 提交意见反馈;成功时后端返回 201。 */
export async function submitFeedback(payload: FeedbackPayload): Promise<void> {
  await http.post('/feedback', payload)
}

/**
 * 启动配置(``GET /api/v1/app/config``,公开接口):最低版本 / 最新版本 / 下载地址。
 *
 * 参数说明:无。
 *
 * 返回参数:``{ min_app_version, latest_version, download_url }``。
 *
 * 使用示例:``const config = await fetchAppConfig()``(见 ``features/settings/AboutPage.vue``)。
 *
 * 备注信息:关于页的「检查更新」只读这条既有接口,不新增后端链路 ——
 * 它同时是 App 的版本护栏数据源,网页端借用同一份事实。
 */
export async function fetchAppConfig(): Promise<AppConfig> {
  const { data } = await http.get('/app/config')
  return data as AppConfig
}
