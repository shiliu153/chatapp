<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberDialog from '@/components/ember/EmberDialog.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberPhotoGrid from '@/components/ember/EmberPhotoGrid.vue'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'
import EmberTagPicker from '@/components/ember/EmberTagPicker.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import NicknameField from './NicknameField.vue'
import ProfileVoiceCard from './ProfileVoiceCard.vue'
import PublicProfileDetails from './PublicProfileDetails.vue'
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
const router = useRouter()
const scrolled = usePageScrolled()

/** 二级页返回:直接打开链接时没有上一页,退回「我」 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'mine' })
}

const GENDERS = [
  { value: 'female', label: '女生' },
  { value: 'male', label: '男生' },
]

const nickname = ref('')
const gender = ref('')
const birthday = ref('')
const city = ref('')
const bio = ref('')
/** 上次保存的简介基线(功能 09):只用于「恢复上次保存的简介」,保存成功后同步更新 */
const savedBio = ref('')
const tagIds = ref<number[]>([])
const error = ref('')
const saved = ref(false)
const submitting = ref(false)
const previewOpen = ref(false)

// 已保存的生日沿用服务端周岁。编辑中的生日按服务端时区计算,只传年龄给预览。
function previewAge() {
  if (!birthday.value) return null
  if (birthday.value === store.profile?.birthday) return store.profile.age
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
  const years = Number(today.slice(0, 4)) - Number(birthday.value.slice(0, 4))
  const age = years - Number(today.slice(5) < birthday.value.slice(5))
  return age > 0 ? age : null
}

const preview = computed(() => {
  const profile = store.profile
  const tags = store.tags.length ? store.tags : (profile?.tags ?? [])
  return {
    nickname: nickname.value.trim(),
    age: previewAge(),
    city: city.value.trim(),
    bio: bio.value.trim(),
    tags: tags.filter((tag) => tagIds.value.includes(tag.id)),
    photos: (profile?.photos ?? []).filter((photo) => photo.status === 'approved'),
    voice: profile?.voice?.status === 'ready' ? profile.voice : null,
  }
})

onMounted(async () => {
  if (!store.profile) await store.load()
  nickname.value = store.profile?.nickname ?? ''
  gender.value = store.profile?.gender ?? ''
  birthday.value = store.profile?.birthday ?? ''
  city.value = store.profile?.city ?? ''
  bio.value = store.profile?.bio ?? ''
  savedBio.value = bio.value
  tagIds.value = (store.profile?.tags ?? []).map((t) => t.id) ?? []
})

/** 简介改过之后才给「恢复上次保存的简介」(功能 09);只还原这一栏 */
const bioChanged = computed(() => bio.value !== savedBio.value)

function restoreBio(): void {
  bio.value = savedBio.value
}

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
    // 保存成功:基线跟着换成刚保存的简介(下次再改才又能恢复)
    savedBio.value = store.profile?.bio ?? bio.value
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
  <div class="profile-edit">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">编辑资料</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="profile-edit__body">
      <EmberFormCard title="资料" description="资料越完整,越容易被喜欢" :error="error">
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
          <EmberButton
            v-if="bioChanged"
            class="profile-edit__restore"
            variant="text"
            data-test="profile-edit-bio-restore"
            @click="restoreBio"
          >
            恢复上次保存的简介
          </EmberButton>
          <EmberTagPicker v-model="tagIds" />
          <ProfileVoiceCard />
          <EmberPhotoGrid />
        </div>
        <p v-if="saved" class="profile-edit__saved">已保存</p>
        <EmberButton
          class="profile-edit__preview"
          variant="secondary"
          block
          :disabled="!store.profile"
          @click="previewOpen = true"
        >
          预览公开资料
        </EmberButton>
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
    </div>
    <EmberDialog v-if="previewOpen" title="别人看到的我" @close="previewOpen = false">
      <p class="profile-edit__hint">按当前填写的内容预览，文字和标签保存后生效。只展示已通过审核的照片。</p>
      <PublicProfileDetails :profile="preview" />
    </EmberDialog>
  </div>
</template>

<style scoped>
.profile-edit {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
.profile-edit__body {
  flex: 1;
  padding: var(--space-20);
}
/* `EmberFormCard` 自带的外壳是按「整页准入表单」写的(100vh + 居中 + 页面底色),
   这里是带顶栏的二级页,三件事已由页面与顶栏承担 —— 退掉 100vh/底色,不改卡片宽度 */
.profile-edit__body :deep(.ember-auth-card-wrap) {
  min-height: 0;
  padding: 0;
  background-color: transparent;
}
.profile-edit__form {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
}
.profile-edit__hint {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.profile-edit__saved {
  margin: 0;
  color: var(--color-status-success);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.profile-edit__restore {
  align-self: flex-start;
}
</style>
