<script setup lang="ts">
import { useId } from 'vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import { useSessionStore } from '@/stores/session'

/**
 * 被顶下线遮罩(W-5.6b page spec §3.2;spec §3.3「被顶下线」/ §9.3)。
 *
 * 全屏 `overlay.scrim` + 居中 `.ember-card`:标题 17/w600 + 说明 13 `text.secondary` +
 * 主按钮「重新登录」+ 文字按钮「知道了」。
 *
 * 标题与说明**不再写死**:由 `session.kickedNotice` 按服务端给的 reason 出(issue 789)——
 * 「其他设备登录」只是 `multi_device` / 未知 reason 的那一句,封禁 / 注销 / 退出所有设备
 * 各有自己的文案(映射表在 `im/kick-reason.ts`)。
 *
 * **没有关闭 X**(保留原 `AppKickedOverlay` 的语义):此时会话已被
 * `session.resetSession(true)` 清空,遮罩下面就是登录页 —— 关掉不等于「恢复」,
 * 只等于多点一次。所以两个按钮都只做「承认」这一件事,出口相同。
 *
 * 读屏:`role="alertdialog"` + `aria-modal`,标题与说明用 id 关联(§8.4)。
 */
const session = useSessionStore()
const uid = useId()
const titleId = `ember-kicked-title-${uid}`
const descId = `ember-kicked-desc-${uid}`
</script>

<template>
  <div
    v-if="session.kicked"
    class="ember-kicked-overlay"
    role="alertdialog"
    aria-modal="true"
    :aria-labelledby="titleId"
    :aria-describedby="descId"
  >
    <div class="ember-kicked-overlay__panel ember-card">
      <h2 :id="titleId" class="ember-kicked-overlay__title">{{ session.kickedNotice.title }}</h2>
      <p :id="descId" class="ember-kicked-overlay__desc">{{ session.kickedNotice.desc }}</p>
      <div class="ember-kicked-overlay__actions">
        <EmberButton block size="lg" @click="session.acknowledgeKicked()">
          重新登录
        </EmberButton>
        <EmberButton variant="text" block @click="session.acknowledgeKicked()">
          知道了
        </EmberButton>
      </div>
    </div>
  </div>
</template>
