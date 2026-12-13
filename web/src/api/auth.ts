import { http } from './http'
import type { LoginResult } from './types'

/**
 * 校验 6 位 PIN 并登录(未注册自动建号)。
 *
 * 接口名 `/auth/sms/verify` 与请求体字段 `code` 都是历史包袱:PIN 模式下它们校验的是
 * 每账号独立的准入 PIN(见 `docs/api/auth.md` 1.2)。
 * 浏览器不带 `refresh`:它在 HttpOnly Cookie 里,JS 读不到。
 */
export async function verify(phone: string, code: string): Promise<LoginResult> {
  const { data } = await http.post('/auth/sms/verify', { phone, code })
  return {
    access: data.access,
    isNewUser: Boolean(data.is_new_user),
    userId: Number(data.user_id),
  }
}

/** 注销:拉黑 refresh 并清除 Cookie。幂等,重复调用也返回 204。 */
export async function logout(): Promise<void> {
  await http.post('/auth/logout', {})
}

/**
 * 退出**所有**登录设备(两端会话版本各 +1,并踢掉全部在线 IM 会话)。
 *
 * 参数说明:无。
 *
 * 返回参数:无返回值;成功即生效,后续任何端都要重新登录。
 *
 * 使用示例:``await logoutAll()``(见 ``stores/devices.ts`` 的 ``logoutAll``)。
 *
 * 备注信息:这是不可恢复操作(当前端也会被踢),调用点必须先二次确认;
 * 当前端的踢出走既有的 ``sessionEvents``「清凭证回登录页」通道,不在这里处理。
 */
export async function logoutAll(): Promise<void> {
  await http.post('/auth/logout/all', {})
}
