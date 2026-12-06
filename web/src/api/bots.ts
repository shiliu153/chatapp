import { http } from './http'
import type {
  BotBindingRead,
  BotBindingState,
  BotBindResponse,
  BotMemoryList,
  BotRecommended,
} from './types'

/**
 * 感情 bot 的六个用户侧接口(P0 / P1 已交付,契约见 docs/api/bot.md)。
 *
 * **消息不走这里**:聊天必须走 IM WS,后端刻意没有 `POST /bots/{id}/messages`
 * (同一段对话两套落库路径会打架),所以本模块只有卡片、绑定与记忆三组。
 *
 * 401 一律由 `http.ts` 的刷新通道处理,页面只看 `ApiError`。
 */

/**
 * 「换一个」最多带 32 个已看过的原型代号(后端 `bot/views.py::BIND_SKIP_MAX`,
 * 多出的部分后端会静默截断 —— 前端自己先卡住,好在按钮上体现「换完了」)。
 */
export const BOT_SKIP_MAX = 32

/** 记忆列表每页条数(后端默认 20、上限 100;页面是「加载更多」而不是无限滚动)。 */
export const BOT_MEMORY_PAGE_SIZE = 20

/**
 * 发现页卡片:未绑定返回推荐预览,已绑定直接返回当前实例(不换人)。
 *
 * 参数说明:
 *   skip: 已经看过的原型代号(「换一个」累积),空数组时不带该参数。
 *
 * 返回参数:
 *   `{bound: false, preview}` 或 `{bound: true, instance}`。
 *
 * 使用示例:
 *   `const card = await fetchRecommended(['xiaoman'])`(见 `stores/bot.ts`)
 *
 * 备注信息:
 *   一个可用原型都没有时后端回 403 + `40303`(原型没种),调用方据此**整行不渲染**。
 */
export async function fetchRecommended(skip: readonly string[] = []): Promise<BotRecommended> {
  const params = skip.length > 0 ? { skip: skip.join(',') } : undefined
  const { data } = await http.get<BotRecommended>('/bots/recommended', { params })
  return data
}

/**
 * 绑定一个 bot(幂等:已有进行中的绑定会返回同一个实例)。
 *
 * 参数说明:
 *   personaSlug: 来自 `/bots/recommended` 的 `preview.persona_slug`,原样带回。
 *
 * 返回参数:
 *   `user_id` 是 bot 的账号 id,同时就是 IM 会话的对端(`u<user_id>`)。
 *
 * 使用示例:
 *   `const {user_id} = await bindBot('xiaoman')`
 *
 * 备注信息:
 *   IM 不可用时后端**整笔回滚**并回 503(没有 `code`,纯 HTTP 语义)—— 卡片保持原样,
 *   页面只弹一句 Toast。
 */
export async function bindBot(personaSlug: string): Promise<BotBindResponse> {
  const { data } = await http.post<BotBindResponse>('/bots/bind', { persona_slug: personaSlug })
  return data
}

/**
 * 结束当前会话(DELETE /bots/bind)。
 *
 * 参数说明:
 *   purge: `true` 时同时清空 Ta 的记忆(设置页的勾选项)。
 *
 * 返回参数:
 *   204 无正文;没有进行中的绑定时后端回 403 + `40304`。
 *
 * 使用示例:
 *   `await endBinding({purge: purgeChecked})`
 *
 * 备注信息:
 *   清记忆失败不会让整笔失败(解绑是主诉求,后端只记日志),所以这里不需要额外兜底。
 */
export async function endBinding(options: { purge?: boolean } = {}): Promise<void> {
  const params = options.purge ? { purge: 1 } : undefined
  await http.delete('/bots/bind', { params })
}

/**
 * 读两个开关的真值(GET /bots/binding)。
 *
 * 参数说明:无。
 *
 * 返回参数:
 *   `{memory_enabled, proactive_enabled, status}`(比 PATCH 的响应多一个 `status`)。
 *
 * 使用示例:
 *   `const state = await getBinding()`(记忆页首屏,见 `stores/bot.ts::loadBindingState`)
 *
 * 备注信息:
 *   纯读:后端只查一次库、不写库、不排任务,所以读开关**只走这里**,不要再用 PATCH 冒充读。
 *   没有绑定时后端回 403 + `40304`,调用方按「未绑定」渲染,不报错。
 */
export async function getBinding(): Promise<BotBindingRead> {
  const { data } = await http.get<BotBindingRead>('/bots/binding')
  return data
}

/**
 * 改两个开关:长期记忆 / 主动消息(PATCH /bots/binding)。
 *
 * 参数说明:
 *   patch: 只传要改的那个字段;两个字段都可选。
 *
 * 返回参数:
 *   改完之后两个开关的真实状态(服务端回读)。
 *
 * 使用示例:
 *   `const state = await patchBinding({memory_enabled: false})`
 *
 * 备注信息:
 *   **写接口**:读当前值走 `getBinding()`(空 body 的 PATCH 没有语义,别拿它当读)。
 *   没有绑定时后端同样回 403 + `40304`。
 */
export async function patchBinding(patch: {
  memory_enabled?: boolean
  proactive_enabled?: boolean
}): Promise<BotBindingState> {
  const { data } = await http.patch<BotBindingState>('/bots/binding', patch)
  return data
}

/**
 * 记忆列表(游标分页,按写入时间倒序)。
 *
 * 参数说明:
 *   limit: 每页条数。
 *   cursor: 上一页返回的 `next_cursor`,首页不传。
 *
 * 返回参数:
 *   `{items, next_cursor}`;`next_cursor` 为 null 表示没有下一页。
 *
 * 使用示例:
 *   `const page = await fetchMemories(20, null)`
 *
 * 备注信息:
 *   `id` 是 Qdrant 点 id(UUID 字符串),只能原样回传,**不要**解析成数字或按它排序。
 */
export async function fetchMemories(
  limit: number,
  cursor: string | null,
): Promise<BotMemoryList> {
  const params: Record<string, string | number> = { limit }
  if (cursor) params.cursor = cursor
  const { data } = await http.get<BotMemoryList>('/bots/memories', { params })
  return data
}

/**
 * 删一条记忆(立即生效,下一轮就读不到;不影响对话记录)。
 *
 * 参数说明:
 *   memoryId: 记忆 id(UUID 字符串,原样回传)。
 *
 * 返回参数:
 *   204 无正文。
 *
 * 使用示例:
 *   `await deleteMemory(item.id)`
 *
 * 备注信息:
 *   「不存在」与「别人的记忆」后端都回 404 + `40404`(分开回等于泄漏「这个 id 存在」)。
 */
export async function deleteMemory(memoryId: string): Promise<void> {
  await http.delete(`/bots/memories/${encodeURIComponent(memoryId)}`)
}

/**
 * 清空当前会话的全部长期记忆(立即生效,不影响对话记录)。
 *
 * 参数说明:无。
 *
 * 返回参数:
 *   204 无正文。
 *
 * 使用示例:
 *   `await clearMemories()`
 *
 * 备注信息:
 *   记忆存储不可用时后端回 503;页面按「清空失败」就地提示,不假装清掉了。
 */
export async function clearMemories(): Promise<void> {
  await http.delete('/bots/memories')
}
