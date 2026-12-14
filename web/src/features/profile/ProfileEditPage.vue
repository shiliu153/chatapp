<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberPhotoGrid from '@/components/ember/EmberPhotoGrid.vue'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'
import EmberTagPicker from '@/components/ember/EmberTagPicker.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import NicknameField from './NicknameField.vue'
import ProfileVoiceCard from './ProfileVoiceCard.vue'
import { useProfileStore } from '@/stores/profile'

/**
 * 编辑资料(W-5.5a page spec §3.3):`EmberFormCard` + 四个输入(昵称 / 性别 / 生日 / 城市)
 * + `EmberTextarea`(简介)+ `EmberTagPicker` + `ProfileVoiceCard` + `EmberPhotoGrid` + 主按钮。
 *
 * 校验与提交口径**一行未改**:`tag_ids` 传空数组 = 清空标签(users.md §2.2),
 * 未满 18 岁等后端文案原样展示,不在前端自己编。
 *
 * 两处与迁移前不同的表达:
 * - 性别换成 `EmberRadioChip`(与完善资料页同一套控件:radio + 胶囊,读屏可念);
 * - 提交失败落**卡片内错误条**(page spec §5「保存失败」),不再挤在昵称框下面。
 *
 * W1(2026-12-14)起昵称框换成 `NicknameField`:与完善资料页同一份实时预检
 * (`users.md` §2.14,400ms 防抖 + 六态提示)。预检只是提示,提交仍由后端唯一索引兜底。
 */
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
const error = ref('')
const saved = ref(false)
const submitting = ref(false)

onMounted(async () => {
  if (!store.profile) await store.load()
  nickname.value = store.profile?.nickname ?? ''
  gender.value = store.profile?.gender ?? ''
  birthday.value = store.profile?.birthday ?? ''
  city.value = store.profile?.city ?? ''
  bio.value = store.profile?.bio ?? ''
  tagIds.value = (store.profile?.tags ?? []).map((t) => t.id) ?? []
})

async function onSubmit() {
  error.value = ''
  saved.value = false
  submitting.value = true
  try {
    await store.save({
      nickname: nickname.value,
      gender: gender.value || undefined,
      birthday: birthday.value || undefined,
      city: city.value,
      bio: bio.value,
      // 空数组 = 清空标签,不能用 undefined —— 否则后端不替换(users.md §2.2)
      tag_ids: tagIds.value,
    })
    saved.value = true
  } catch (e) {
    // 未满 18 岁等校验一律用后端文案,不在前端自己编(users.md §2.2)
    error.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <EmberFormCard title="编辑资料" description="资料越完整,越容易被喜欢" :error="error">
    <div class="profile-edit__form">
      <NicknameField
        v-model="nickname"
        label="昵称"
        placeholder="昵称(最多 20 字)"
        :maxlength="20"
      />
      <EmberRadioChip
        v-model="gender"
        name="gender"
        label="性别"
        block
        :options="GENDERS"
      />
      <EmberField
        v-model="birthday"
        type="date"
        label="生日"
        placeholder="生日"
      />
      <EmberField
        v-model="city"
        label="城市"
        placeholder="城市"
        :maxlength="50"
      />
      <EmberTextarea
        v-model="bio"
        label="简介"
        placeholder="一句话介绍自己(最多 200 字)"
        :maxlength="200"
        :rows="3"
      />
      <EmberTagPicker v-model="tagIds" />
      <ProfileVoiceCard />
      <EmberPhotoGrid />
    </div>
    <p v-if="saved" class="profile-edit__saved">已保存</p>
    <EmberButton
      class="profile-edit__submit"
      variant="primary"
      size="lg"
      block
      :loading="submitting"
      @click="onSubmit"
    >
      保存
    </EmberButton>
  </EmberFormCard>
</template>

<style scoped>
.profile-edit__form {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
}
.profile-edit__saved {
  margin: 0;
  color: var(--color-status-success);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
