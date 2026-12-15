<script setup lang="ts">
import type { PublicProfile } from '@/api/types'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import MessageVoice from '@/features/chat/MessageVoice.vue'
import { PROFILE_VOICE_MAX_SECONDS } from './voiceIntro'

defineProps<{
  profile: Pick<PublicProfile, 'nickname' | 'age' | 'city' | 'bio' | 'tags' | 'photos' | 'voice'>
  online?: boolean
}>()
</script>

<template>
  <div class="user-profile__head">
    <EmberAvatar
      :src="profile.photos[0]?.url ?? null"
      :name="profile.nickname"
      :size="96"
      :online="online"
    />
    <div class="user-profile__headtext">
      <h2 class="user-profile__name">{{ profile.nickname || '神秘人' }}</h2>
      <p class="user-profile__meta">
        {{ profile.age ? `${profile.age} 岁 · ` : '' }}{{ profile.city || '未填城市' }}
      </p>
    </div>
  </div>
  <slot />
  <p v-if="profile.bio" class="user-profile__bio">{{ profile.bio }}</p>

  <div v-if="profile.tags.length" class="user-profile__tags">
    <EmberChip
      v-for="tag in profile.tags"
      :key="tag.id"
      as="span"
      size="sm"
    >
      {{ tag.name }}
    </EmberChip>
  </div>

  <!-- 语音自我介绍是公开的;没录过(voice == null)时整块不渲染,不留空占位 -->
  <div v-if="profile.voice" class="user-profile__voice">
    <span class="user-profile__voice-label">语音自我介绍</span>
    <MessageVoice
      :url="profile.voice.url"
      :duration-ms="profile.voice.duration_ms"
      :max-seconds="PROFILE_VOICE_MAX_SECONDS"
    />
  </div>

  <!-- 只读照片格:同一组 `.ember-photo-grid*` 类,只展示公开照片 -->
  <div v-if="profile.photos.length" class="ember-photo-grid user-profile__photos">
    <figure
      v-for="(photo, index) in profile.photos"
      :key="photo.id"
      class="ember-photo-grid__item"
    >
      <img class="ember-photo-grid__img" :src="photo.url" :alt="`第 ${index + 1} 张照片`" />
    </figure>
  </div>
</template>

<style scoped>
.user-profile__head {
  display: flex;
  align-items: center;
  gap: var(--space-16);
}
.user-profile__headtext {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  min-width: 0;
}
.user-profile__name {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
  letter-spacing: -0.01em;
}
.user-profile__meta {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.user-profile__bio {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.user-profile__tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-8);
}
.user-profile__voice {
  display: flex;
  align-items: center;
  gap: var(--space-12);
  padding: var(--space-12) var(--space-16);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-sunken);
}
.user-profile__voice-label {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
