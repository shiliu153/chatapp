<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import Skeleton from 'primevue/skeleton'
import type { SkeletonPassThroughOptions } from 'primevue/skeleton'
import { parseApiError } from '@/api/error'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberPhotoGrid from '@/components/ember/EmberPhotoGrid.vue'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'
import EmberTagPicker from '@/components/ember/EmberTagPicker.vue'
import NicknameField from '@/features/profile/NicknameField.vue'
import { useProfileStore } from '@/stores/profile'

/**
 * 完善资料页(W-5.1):业务逻辑与提交字段**一行没改**,只换外壳。
 * 照片格与标签选择在 W-5.5a 换成了 `EmberPhotoGrid` / `EmberTagPicker`(旧组件已删),
 * 这里只改 import 与标签名 —— props / emits 与旧组件一一对应,行为不变。
 * **`.photo-grid__input` 这个类名是 e2e 契约**(`ci-smoke` 靠它上传照片并等过审)。
 *
 * W1(2026-12-14)起昵称框换成 `NicknameField`:多一条 400ms 防抖的实时预检提示
 * (`users.md` §2.14)。提示是**建议**不是拦截,提交口径与文案一行未改。
 */
const router = useRouter()
const store = useProfileStore()

const GENDERS = [
  { value: 'female', label: '女生' },
  { value: 'male', label: '男生' },
]

const nickname = ref('')
const gender = ref('')
const birthday = ref('')
const city = ref('')
const bio = ref('')
const tagIds = ref<number[]>([])
const formError = ref('')
const loading = ref(true)
const submitting = ref(false)

/** 骨架占位条:5 条够盖住「昵称 / 性别 / 生日 / 城市 / 简介」那一屏(page spec §4 loading)。 */
const skeletonPt: SkeletonPassThroughOptions = { root: { class: 'ember-skeleton' } }

onMounted(async () => {
  try {
    if (!store.profile) await store.load()
    const p = store.profile
    if (!p) return
    nickname.value = p.nickname
    gender.value = p.gender
    birthday.value = p.birthday ?? ''
    city.value = p.city
    bio.value = p.bio
    tagIds.value = p.tags.map((t) => t.id)
  } finally {
    loading.value = false
  }
})

async function onSubmit(): Promise<void> {
  formError.value = ''
  submitting.value = true
  try {
    await store.save({
      nickname: nickname.value,
      gender: gender.value || undefined,
      birthday: birthday.value || undefined,
      city: city.value,
      bio: bio.value,
      tag_ids: tagIds.value,
    })
    await router.push({ name: 'discovery' })
  } catch (e) {
    formError.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <EmberFormCard title="完善资料" description="填完这些就可以开始滑卡了" :error="formError">
    <div v-if="loading" class="onboarding__skeleton" aria-hidden="true">
      <Skeleton
        v-for="n in 5"
        :key="n"
        unstyled
        height="var(--size-control-height)"
        :pt="skeletonPt"
      />
    </div>
    <template v-else>
      <NicknameField
        v-model="nickname"
        placeholder="昵称"
        :maxlength="20"
        autocomplete="nickname"
        @enter="onSubmit"
      />
      <EmberRadioChip
        v-model="gender"
        name="gender"
        label="性别"
        block
        :options="GENDERS"
      />
      <EmberField v-model="birthday" type="date" placeholder="生日" />
      <EmberField
        v-model="city"
        placeholder="城市"
        :maxlength="50"
        autocomplete="address-level2"
      />
      <EmberField v-model="bio" placeholder="一句话介绍自己" :maxlength="200" />
      <EmberTagPicker v-model="tagIds" />
      <EmberPhotoGrid />
      <EmberButton
        class="onboarding__submit"
        variant="primary"
        size="lg"
        block
        :loading="submitting"
        @click="onSubmit"
      >
        开始使用
      </EmberButton>
    </template>
  </EmberFormCard>
</template>

<style scoped>
.onboarding__skeleton {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
</style>
