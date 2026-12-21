/**
 * 演示模式账号(issue 939)。
 *
 * ⚠️ 这是**公开的展示账号**:手机号与 PIN 都会被打进前端产物,打开网页的人都能看到。
 * 它不是秘密,也不是安全凭证 —— 演示号仍然是普通账号,登录照走准入名单 + PIN 校验。
 * 换演示号 / 换 PIN 只改 `web/.env.production` 这一处。
 *
 * 两个环境变量**都非空**才算启用演示模式。`.env.development` / `.env.test` 不写这两个
 * 变量 → 本地开发与 vitest 里演示模式关闭,路由守卫与协议弹窗的行为与改前完全一致。
 */
const phone = import.meta.env.VITE_DEMO_PHONE
const pin = import.meta.env.VITE_DEMO_PIN

/** 演示账号;`null` = 演示模式未启用(未配置环境变量)。 */
export const DEMO_ACCOUNT: { phone: string; pin: string } | null =
  phone && pin ? { phone, pin } : null
