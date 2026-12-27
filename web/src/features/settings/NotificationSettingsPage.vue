<script setup lang="ts">
import { useRouter } from 'vue-router'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import EmberSwitch from '@/components/ember/EmberSwitch.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'

/**
 * 通知设置(W-5.5b page spec §3.4「通知设置」:设置行 + 开关 ×N)。
 *
 * 推送本身还没做(消息推送已明确不做,见 AGENTS.md §一·五「所有待办统一在…」),所以这两个开关是
 * **占位**:恒为关、`disabled`、右边标「即将上线」。口径与迁移前一致 —— 不调接口、
 * 不写任何本地设置,页面底部那句话说清楚「不会保存任何设置」。
 *
 * 两个开关都用 `hideLabel`:可见文字标签由 `EmberSettingsTile` 的行标题承担
 * (spec §7 第 2 条:开关必须有可见文字,但不许同一句话在屏幕上演两遍)。
 */
const router = useRouter()
const scrolled = usePageScrolled()

const rows = [
  { title: '新配对提醒', desc: '有人和你互相喜欢时提醒你' },
  { title: '新消息提醒', desc: '收到新消息时提醒你' },
]

/** 二级页返回:直接打开链接时没有上一页,退回设置。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'settings' })
}
</script>

<template>
  <div class="notify">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">通知设置</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="notify__body">
      <div class="ember-card notify__list">
        <EmberSettingsTile
          v-for="row in rows"
          :key="row.title"
          static
          :title="row.title"
          :subtitle="row.desc"
        >
          <span class="notify__soon ember-settings-tile__value">即将上线</span>
          <EmberSwitch
            class="notify__switch"
            :model-value="false"
            :label="row.title"
            hide-label
            disabled
          />
        </EmberSettingsTile>
      </div>

      <p class="notify__hint">
        推送功能将在后续版本上线,届时可以分别控制这两类提醒。当前开关仅为占位,不会保存任何设置。
      </p>
    </div>
  </div>
</template>

<style scoped>
.notify {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.notify__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
/* 行自带左右内边距,卡只负责圆角与层级 */
.notify__list {
  display: flex;
  flex-direction: column;
  padding: 0;
  overflow: hidden;
}
.notify__soon {
  margin-right: var(--space-12);
}
.notify__hint {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
