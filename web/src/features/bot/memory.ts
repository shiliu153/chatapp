/**
 * 记忆类型的六个中文名(page spec `2026-12-06-bot-pages-spec.md` §4.1;设计稿 §6.1)。
 *
 * 为什么不在页面里内联一张 map:六类是全端一致的**词表**(App 侧同款),散在模板里
 * 复制两份之后必然漂移;抽成一个模块,单测可以逐项钉住,页面只负责排版。
 *
 * 后端 `kind` 是自由字符串(生成物里写的是 `string`),所以这里必须容错:
 * 认不出的类型按「事实」显示,而不是把英文代号 `/` 空字符串甩给用户。
 */

/** 六类记忆:代号 → 中文名。顺序即 page spec §4.1 列出的顺序。 */
export const MEMORY_KIND_LABELS = {
  fact: '事实',
  preference: '偏好',
  event: '事件',
  relation: '关系',
  boundary: '边界',
  goal: '目标',
} as const satisfies Record<string, string>

/** 六类之一;认不出时按 `fact` 处理(见 `memoryKindLabel`)。 */
export type MemoryKind = keyof typeof MEMORY_KIND_LABELS

/** 兜底用的那一类:后端新增类型时,前端至少能给出一个说得通的中文名。 */
const FALLBACK_KIND: MemoryKind = 'fact'

/**
 * 把后端的 `kind` 翻成中文 chip 文案。
 *
 * 参数说明:
 *   kind: 后端给的记忆类型(`fact` / `preference` / … 大小写不敏感)。
 *
 * 返回参数:
 *   中文名(认不出的类型返回「事实」)。
 *
 * 使用示例:
 *   `memoryKindLabel('boundary')` → `'边界'`(见 `MemoriesPage.vue`)
 *
 * 备注信息:
 *   只做展示映射,**不**参与任何请求参数 —— 记忆的增删都按 `id` 走,类型只给用户看。
 */
export function memoryKindLabel(kind: string): string {
  const key = kind.trim().toLowerCase() as MemoryKind
  return MEMORY_KIND_LABELS[key] ?? MEMORY_KIND_LABELS[FALLBACK_KIND]
}

/**
 * 把记忆的 `created_at`(ISO 8601,带时区)压成日期 `YYYY-MM-DD`。
 *
 * 参数说明:
 *   iso: 后端给的 ISO 8601 时间串。
 *
 * 返回参数:
 *   本地时区的日期串;解析不出来时返回空串(页面据此整段不渲染,不显示 `Invalid Date`)。
 *
 * 使用示例:
 *   `formatMemoryDate('2026-12-03T10:00:00+08:00')` → `'2026-12-03'`
 *
 * 备注信息:
 *   记忆行只需要「哪一天记的」—— 具体到分秒对用户没有意义,反而在 12 号字里更糊。
 */
export function formatMemoryDate(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}
