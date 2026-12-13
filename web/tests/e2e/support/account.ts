import { writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, type Page } from '@playwright/test'

/** 1×1 PNG(测试用照片,免去往仓库塞二进制)。 */
const PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='

export function fixturePhoto(): string {
  const path = join(tmpdir(), `hb-e2e-${Date.now()}-${Math.random().toString(36).slice(2)}.png`)
  writeFileSync(path, Buffer.from(PNG_BASE64, 'base64'))
  return path
}

/**
 * 关掉首启的协议弹窗(每个新 context 都是干净 localStorage,必然出现)。
 * 不处理的话它会盖住登录表单,`fill` 会一直等不到可交互的元素。
 */
export async function acceptLegalGate(page: Page): Promise<void> {
  const gate = page.locator('.legal-gate')
  if ((await gate.count()) === 0) return
  await gate.locator('input[type="checkbox"]').check()
  await gate.locator('.legal-gate__submit').click()
  await expect(gate).toHaveCount(0)
}

/**
 * 用手机号 + 6 位 PIN 登录(未注册自动建号)。
 *
 * 准入凭证自 2026-12-12 起是每账号独立的 PIN(报告 S1),但 e2e 库里没有名单行,
 * 所以这个号码落在**迁移窗口**里:走的是固定码 `123456`(`docs/api/conventions.md`
 * 「测试环境专用行为」)。固定码存在 Redis 里、只有 `POST /auth/sms/send` 会写它,
 * 而登录页已经没有那个按钮了(PIN 模式下它什么都不做,见 #741)—— 所以这里直接调接口
 * 把码备好,再在界面上填 PIN 提交。
 *
 * 真实用户不需要这一步:他们的 PIN 由运营在 `/ops/allowlist/` 生成、当面交付,
 * 校验走 `accounts.pins.verify_pin`,根本不查 Redis。
 */
export async function login(page: Page, phone: string): Promise<void> {
  const primed = await page.request.post('/api/v1/auth/sms/send', { data: { phone } })
  expect(
    primed.ok(),
    `备码失败(POST /auth/sms/send):${primed.status()} ${await primed.text()}`,
  ).toBeTruthy()

  await page.goto('/login')
  await acceptLegalGate(page)
  await page.getByPlaceholder('手机号').fill(phone)
  await page.getByPlaceholder('PIN（6 位数字）').fill('123456')
  await page.getByRole('button', { name: '登录' }).click()
}

/**
 * 走完「完善资料」:昵称/性别/生日/城市/简介 + 一张照片。
 *
 * 简介不能漏 —— 后端的完善判定是 nickname/gender/birthday/city/bio + ≥1 张过审照片
 * (`users/models.py::missing_fields`),漏一项资料就是 incomplete,永远不会进别人的候选卡,
 * 主干流程会在「滑卡」那一步卡死。
 *
 * `city` 由调用方给:主干流程用它把双方候选池收窄到「只有对方」(候选池是随机序)。
 */
export async function completeProfile(
  page: Page,
  nickname: string,
  city = '上海',
): Promise<void> {
  await page.getByPlaceholder('昵称').fill(nickname)
  // 性别是原生 radio(EmberRadioChip,role=radio):W-5.1 起不再是 <button>
  await page.getByRole('radio', { name: '女生' }).click()
  await page.locator('input[type="date"]').fill('2000-01-01')
  await page.getByPlaceholder('城市').fill(city)
  await page.getByPlaceholder('一句话介绍自己').fill('很高兴认识你')

  // 先传照片并等它真的回来(徽标出现),否则提交时资料仍缺 photos
  await page.locator('.photo-grid__input').setInputFiles(fixturePhoto())
  await expect(page.locator('.photo-grid__badge')).toHaveCount(1, { timeout: 15_000 })

  await page.getByRole('button', { name: '开始使用' }).click()
  await page.waitForURL('**/home/discovery', { timeout: 15_000 })
}

/**
 * 每次运行用不同号段,避免历史数据(划过/配对)干扰。
 *
 * 必须是 **11 位**:后端 `accounts/serializers.py::PHONE_RE` 卡的是 `^1[3-9]\d{9}$`,
 * 计划原文的 `139 + 6 位 + 1 位` 只有 10 位,发验证码就会被 400 拒掉。
 */
export function freshPhone(suffix: number): string {
  const tail = String(Date.now()).slice(-7) // 后 7 位,保证时间不同则号码不同
  return `139${tail}${suffix}`
}
