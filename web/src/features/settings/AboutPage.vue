<script setup lang="ts">
import { useRouter } from 'vue-router'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { APP_ICP, APP_NAME, APP_VERSION } from './appInfo'

/**
 * 关于(W-5.5b page spec §3.4「关于页」):`.ember-card` + 版本号 `caption`
 * + 协议链接(文字按钮)。版本号仍读 `appInfo.ts`(生成自 `package.json` 的
 * `__APP_VERSION__`,升版本不需要动这里)。
 *
 * 品牌标记从旧设计体系的渐变方块换成 `surface.sunken` 圆底 + 朱砂填心:规范禁用装饰性
 * 渐变(§3.5 / §18.2)。那套渐变变量已随兼容层在 W-5.6c 一并删除,本页不引用任何旧别名。
 *
 * page spec 里的「检查更新」**没有做**:Web 没有更新检查链路(版本护栏走
 * `/auth/version` 的 `MIN_APP_VERSION`),凭空点一个按钮什么都不会发生 —— 记进遗留。
 */
const router = useRouter()
const scrolled = usePageScrolled()

/** 二级页返回:直接打开链接时没有上一页,退回设置。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'settings' })
}
</script>

<template>
  <div class="about">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <IconCaretLeft :size="22" />
      </button>
      <h1 class="ember-page-header__title">关于</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="about__body">
      <div class="ember-card about__card">
        <div class="about__brand">
          <span class="about__mark" aria-hidden="true">
            <IconHeartFill :size="32" />
          </span>
          <span class="about__name">{{ APP_NAME }}</span>
          <span class="about__version">版本 {{ APP_VERSION }}</span>
        </div>

        <nav class="about__links" aria-label="协议与政策">
          <EmberSettingsTile
            class="about__agreement"
            title="用户协议"
            :to="{ name: 'legal-agreement' }"
          />
          <EmberSettingsTile
            class="about__privacy"
            title="隐私政策"
            :to="{ name: 'legal-privacy' }"
          />
        </nav>
      </div>

      <p v-if="APP_ICP" class="about__icp">{{ APP_ICP }}</p>
      <p class="about__copyright">© 2026 {{ APP_NAME }}</p>
    </div>
  </div>
</template>

<style scoped>
.about {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.about__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.about__card {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  padding: 0;
  overflow: hidden;
}
.about__brand {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
  padding-top: var(--space-32);
}
/* 品牌标记:圆底 + 朱砂填心,不用渐变(§3.5 禁用装饰性渐变) */
.about__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 72px;
  height: 72px;
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-sunken);
  color: var(--color-brand-default);
}
.about__name {
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.about__version {
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.about__links {
  display: flex;
  flex-direction: column;
}
.about__icp,
.about__copyright {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  text-align: center;
}
</style>
