/** 语音通话 TURN 临时凭证接口(2026-12-31 计划 Task 6)。 */
import { ApiError } from './error'
import { http } from './http'
import type { TurnCredentials } from '@/call/types'

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0
}

/** 校验后端 200 响应形状;缺字段/空数组一律按本地错误抛出 `ApiError`。 */
export function parseTurnCredentials(data: unknown): TurnCredentials {
  const body = data && typeof data === 'object' ? (data as Record<string, unknown>) : null
  const urls = body?.urls
  const valid =
    body !== null &&
    Array.isArray(urls) &&
    urls.length > 0 &&
    urls.every(isNonEmptyString) &&
    isNonEmptyString(body.username) &&
    isNonEmptyString(body.credential) &&
    typeof body.ttl === 'number' &&
    Number.isFinite(body.ttl) &&
    body.ttl > 0
  if (!valid) {
    throw new ApiError(0, 'TURN 凭证响应格式不正确')
  }
  return {
    urls: urls as string[],
    username: body.username as string,
    credential: body.credential as string,
    ttl: body.ttl as number,
  }
}

/** 页面/store 通过本模块取 TURN 凭证;401 由 `http.ts` 统一刷新。 */
export async function fetchTurnCredentials(): Promise<TurnCredentials> {
  const { data } = await http.post('/im/call/turn_credentials')
  return parseTurnCredentials(data)
}
