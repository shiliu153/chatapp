<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Candidate } from '@/api/types'

/**
 * 滑卡卡面(W-5.2 page spec §3.5 / §4):`radius.xl` 大卡 + 底部 `overlay.scrim` 渐变叠字。
 *
 * 取值口径(全部来自 `design/tokens`,页面里不写死色值):
 * - 昵称 `title` 24 **Fraunces** `overlay.on`;年龄 / 城市 `caption` 13 `overlay.on` 90%;
 *   简介 `caption` 13 85%;标签 `micro` 11 + `overlay.on` 22% 底 + `radius.pill`;
 * - 无照片 / 图片失败 = `surface.sunken` + 昵称首字(`title` 24 `text.tertiary`)——
 *   这是**内容占位**,不是空态插画(空态是 `EmberEmpty` 的事);
 * - 在线点:直径 11 + `status.success` + 2px `surface.card` 描边,且必须**同时有语义**
 *   (`aria-label="在线"`,§8.4「颜色不是唯一线索」)。
 */
const props = withDefaults(
  defineProps<{ candidate: Candidate; online?: boolean; myTagIds?: number[] }>(),
  { online: false, myTagIds: () => [] },
)

/**
 * 共同兴趣(功能 03):拿我自己的标签 id 和候选卡现有标签做交集,命中项在卡上标「共同」。
 * 只在已有标签上比对,不额外请求资料、不产生访客记录;无交集时卡片保持原样。
 */
const sharedTagIds = computed(() => new Set(props.myTagIds))
const isShared = (id: number) => sharedTagIds.value.has(id)

/** 图片解码失败后不再重试同一张(否则会一直闪),直接落到首字兜底。 */
const photoBroken = ref(false)

const photoUrl = computed(() => (photoBroken.value ? null : (props.candidate.photos[0]?.url ?? null)))
const tags = computed(() => props.candidate.tags.slice(0, 3))
const meta = computed(() =>
  [props.candidate.age ? `${props.candidate.age} 岁` : '', props.candidate.city]
    .filter(Boolean)
    .join(' · '),
)
/** 无照片时的首字:用 `Array.from` 避免 emoji 昵称被劈成半个代理对。 */
const initial = computed(() => (Array.from(props.candidate.nickname ?? '')[0] ?? '♥').trim())
</script>

<template>
  <article class="candidate-card">
    <img
      v-if="photoUrl"
      class="candidate-card__photo"
      :src="photoUrl"
      alt=""
      @error="photoBroken = true"
    />
    <div v-else class="candidate-card__fallback" aria-hidden="true">{{ initial }}</div>

    <span v-if="props.online" class="candidate-card__online" aria-label="在线" />

    <div class="candidate-card__scrim">
      <h2 class="candidate-card__name">
        {{ props.candidate.nickname || '这个人很神秘' }}
      </h2>
      <p v-if="meta" class="candidate-card__meta">{{ meta }}</p>
      <p v-if="props.candidate.bio" class="candidate-card__bio">{{ props.candidate.bio }}</p>
      <div v-if="tags.length" class="candidate-card__tags">
        <span
          v-for="tag in tags"
          :key="tag.id"
          class="candidate-card__tag"
          :class="{ 'candidate-card__tag--shared': isShared(tag.id) }"
          :data-shared="isShared(tag.id) ? 'true' : undefined"
        >
          <span v-if="isShared(tag.id)" class="candidate-card__tag-mark">共同</span>{{ tag.name }}
        </span>
      </div>
    </div>
  </article>
</template>

<style scoped>
.candidate-card {
  position: relative;
  width: 100%;
  height: 100%;
  overflow: hidden;
  border-radius: var(--radius-xl);
  background-color: var(--color-surface-sunken);
  transition: transform var(--ember-duration-fast) var(--ember-ease-fast);
}
/* 可点卡片的按压反馈(§8.3「卡片 pressed: scale .98」);拖拽中由滑卡台接管 transform */
.candidate-card:active {
  transform: scale(var(--ember-card-press-scale));
}
.candidate-card__photo {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.candidate-card__fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  color: var(--color-text-tertiary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.candidate-card__online {
  position: absolute;
  top: var(--space-16);
  right: var(--space-16);
  width: var(--ember-avatar-online-size);
  height: var(--ember-avatar-online-size);
  border: var(--ember-avatar-online-border) solid var(--color-surface-card);
  border-radius: var(--radius-pill);
  background-color: var(--color-status-success);
}
/* 照片叠字:透明 → overlay.scrim 的底部渐变(spec §3.5) */
.candidate-card__scrim {
  position: absolute;
  inset: auto 0 0 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-40) var(--space-20) var(--space-20);
  background: linear-gradient(to bottom, transparent, var(--color-overlay-scrim));
  color: var(--color-overlay-on);
}
.candidate-card__name {
  margin: 0;
  font-family: var(--font-family-display); /* Fraunces:title 档(spec §4.1) */
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.candidate-card__meta {
  margin: 0;
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  opacity: 0.9;
}
.candidate-card__bio {
  margin: 0;
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  opacity: 0.85;
}
.candidate-card__tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-4);
  margin-top: var(--space-4);
}
.candidate-card__tag {
  padding-block: var(--space-4);
  padding-inline: var(--space-8);
  border-radius: var(--radius-pill);
  /* 「照片上的浅色 chip」:overlay.on 的 22% —— 两种模式下都是同一层白,照片不随主题变 */
  background: color-mix(in srgb, var(--color-overlay-on) 22%, transparent);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
}
/* 共同兴趣:同一层白加浓一档 + 前置「共同」文字(颜色不是唯一线索,§8.4) */
.candidate-card__tag--shared {
  background: color-mix(in srgb, var(--color-overlay-on) 38%, transparent);
}
.candidate-card__tag-mark {
  margin-right: var(--space-4);
  font-weight: var(--font-weight-bold);
}
/* reduced-motion:取消按压缩放(spec §7.3 / §8.4) */
@media (prefers-reduced-motion: reduce) {
  .candidate-card {
    transition-duration: var(--ember-duration-effects);
    transition-timing-function: var(--ember-ease-effects);
  }
  .candidate-card:active {
    transform: none;
  }
}
</style>
