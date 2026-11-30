<script setup lang="ts">
import { computed, onMounted } from 'vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberPhotoGrid from '@/components/ember/EmberPhotoGrid.vue'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import IconFunnel from '@/components/icons/IconFunnel.vue'
import IconGear from '@/components/icons/IconGear.vue'
import IconPencilSimple from '@/components/icons/IconPencilSimple.vue'
import IconWarning from '@/components/icons/IconWarning.vue'
import { useProfileStore } from '@/stores/profile'

/**
 * 「我」(W-5.5a page spec §3.3):一级页,侧栏入口「我」。业务逻辑与请求口径一行未改
 * (资料只读 store,「去完善」仍跳 `/onboarding`,`isIncomplete` / `missingFieldsText`
 * 语义原样沿用),只把外壳换成 Ember:
 *
 * - 头像 hero:`EmberAvatar` **96**(§8.2 头像档位)+ 在线点(自己就在站上,45 秒心跳口径);
 * - 昵称 `text-title` 24 Fraunces / 副信息 `caption` 13 `text.secondary`;
 * - 简介 `text-body` 15;没写时 `text.tertiary`「还没写简介」;
 * - 资料不完整:`.ember-card` + `status.warning` 图标 + 缺项 + 主按钮「去完善」;
 * - 我的照片:`text-subtitle` 17/w600 + `EmberPhotoGrid`(只读,空时三个空位);
 * - 入口三连(编辑资料 / 想找的人 / 设置):`EmberSettingsTile` ×3 + Phosphor 图标。
 */
const store = useProfileStore()

/** 空态 / 错误态插画(与 App 侧同一批 unDraw 导出物,见 public/illustrations/README.md) */
const ERROR_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

const GENDER_LABEL: Record<string, string> = { female: '女生', male: '男生' }

const photos = computed(() => store.profile?.photos ?? [])
const avatarSrc = computed(() => photos.value[0]?.url ?? null)
/** 副信息:年龄 · 城市 · 性别(空项直接不印,不留「—」占位) */
const meta = computed(() =>
  [
    store.profile?.age ? `${store.profile.age} 岁` : '',
    store.profile?.city || '',
    GENDER_LABEL[store.profile?.gender ?? ''] ?? '',
  ]
    .filter(Boolean)
    .join(' · '),
)

function reload(): void {
  store.load().catch(() => {})
}

onMounted(() => {
  if (!store.profile) reload()
})
</script>

<template>
  <section class="my-profile">
    <!-- 加载失败:错误形态 + 重试(page spec §5);失败信息在 store.error 里 -->
    <EmberEmpty
      v-if="!store.profile && store.error"
      :illustration="ERROR_ART"
      title="没能加载出来"
      :description="store.error"
    >
      <EmberButton variant="primary" size="md" @click="reload">重试</EmberButton>
    </EmberEmpty>

    <template v-else>
      <header class="my-profile__hero">
        <EmberAvatar
          class="my-profile__avatar"
          :src="avatarSrc"
          :name="store.profile?.nickname"
          :size="96"
          :online="!!store.profile"
        />
        <h1 class="my-profile__name">{{ store.profile?.nickname || '未设置昵称' }}</h1>
        <p v-if="meta" class="my-profile__meta">{{ meta }}</p>
        <p class="my-profile__bio" :class="{ 'my-profile__bio--empty': !store.profile?.bio }">
          {{ store.profile?.bio || '还没写简介' }}
        </p>
      </header>

      <div v-if="store.isIncomplete" class="my-profile__complete ember-card">
        <IconWarning class="my-profile__complete-icon" :size="20" />
        <p class="my-profile__complete-text">还差:{{ store.missingFieldsText }}</p>
        <RouterLink :to="{ name: 'onboarding' }">
          <EmberButton variant="primary" size="md">去完善</EmberButton>
        </RouterLink>
      </div>

      <section class="my-profile__photos">
        <h2 class="my-profile__section">我的照片</h2>
        <EmberPhotoGrid :editable="false" />
      </section>

      <nav class="my-profile__links ember-card" aria-label="资料与设置">
        <EmberSettingsTile title="编辑资料" :to="{ name: 'profile-edit' }">
          <template #icon><IconPencilSimple :size="20" /></template>
        </EmberSettingsTile>
        <EmberSettingsTile title="想找的人" :to="{ name: 'preference' }">
          <template #icon><IconFunnel :size="20" /></template>
        </EmberSettingsTile>
        <EmberSettingsTile title="设置" :to="{ name: 'settings' }">
          <template #icon><IconGear :size="20" /></template>
        </EmberSettingsTile>
      </nav>
    </template>
  </section>
</template>

<style scoped>
.my-profile {
  display: flex;
  flex-direction: column;
  gap: var(--space-24);
  width: clamp(560px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-32) var(--space-20);
}
/* 头像 hero:居中的一段(头像 96 + 昵称 + 副信息 + 简介),不套卡片 —— §9.1 的 Hero */
.my-profile__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
  text-align: center;
}
.my-profile__name {
  margin: var(--space-8) 0 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display); /* Fraunces,spec §3.3 */
  font-size: var(--font-size-title); /* 24 */
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
  letter-spacing: -0.01em;
}
.my-profile__meta {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.my-profile__bio {
  max-width: 46ch;
  margin: var(--space-8) 0 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
/* 没写简介:三级色 + 一句引导,不是留白 */
.my-profile__bio--empty {
  color: var(--color-text-tertiary);
}
/* 资料不完整提示:卡片 + warning 图标 + 文案 + 主按钮(page spec §3.3) */
.my-profile__complete {
  display: flex;
  align-items: center;
  gap: var(--space-12);
}
.my-profile__complete-icon {
  flex: none;
  color: var(--color-status-warning);
}
.my-profile__complete-text {
  flex: 1;
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.my-profile__section {
  margin: 0 0 var(--space-12);
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle); /* 17/w600 */
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
/* 入口三连:一张卡里三行,分隔线由 `.ember-settings-tile + .ember-settings-tile` 给 */
.my-profile__links {
  padding: 0;
  overflow: hidden;
}
</style>
