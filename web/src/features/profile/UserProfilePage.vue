<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import * as moderationApi from '@/api/moderation'
import * as usersApi from '@/api/users'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import MessageVoice from '@/features/chat/MessageVoice.vue'
import ReportDialog from '@/features/moderation/ReportDialog.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useFollowingFeedStore } from '@/stores/feed'
import { usePresenceStore } from '@/stores/presence'
import type { PublicProfile, ReportType } from '@/api/types'
import { PROFILE_VOICE_MAX_SECONDS } from './voiceIntro'

/**
 * 别人的资料页(W-5.5a page spec §3.3):**二级页 shell** + 只读资料。
 *
 * 业务逻辑与迁移前一行未改(关注是乐观更新 + 失败回滚、举报走 `ReportDialog`、
 * 拉黑二次确认、404 = 对方不可见且不给「重试」)。视觉按 page spec §3.3:
 * 顶栏(`.ember-page-header`,右侧举报文字按钮)+ `EmberAvatar` 96 + 只读照片格 +
 * 标签 `EmberChip` + 底部危险按钮(拉黑)。
 *
 * 照片格这里**不复用 `EmberPhotoGrid`**:那个组件读写的是「我的资料」store(上传 / 删除),
 * 而这里只有别人的只读 `photos[]`。所以复用同一组 `.ember-photo-grid*` 类画静态格子,
 * 两处视觉一格不差,又不把别人的照片接进上传链路。
 */
const props = defineProps<{ id: string }>()

const router = useRouter()
const scrolled = usePageScrolled()
const presence = usePresenceStore()
const numericId = computed(() => Number(props.id))
const isOnline = computed(() => presence.isOnline(numericId.value))

/** 空态 / 错误态插画:与 App 侧同一批 unDraw 导出物(public/illustrations/README.md) */
const ERROR_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

const profile = ref<PublicProfile | null>(null)
const error = ref('')
/** 404 = 对方已不可见(拉黑/重封禁),给「重试」没有意义 */
const fatal = ref(false)
const notice = ref('')
const reporting = ref(false)

/** 关注态本地副本:乐观更新用(请求失败再回滚),以服务端响应为初始值 */
const following = ref(false)
const followerCount = ref(0)
const followBusy = ref(false)

/** 顶栏标题:资料还没回来时用中性词,不拿昵称占位(那会让标题跳一下) */
const headerTitle = computed(() => profile.value?.nickname || '资料')

function goBack(): void {
  // 直接打开链接时没有上一页,退回发现页(顶栏的返回不能点了没反应)
  if (window.history.length > 1) void router?.back()
  else void router?.push({ name: 'discovery' })
}

async function load() {
  error.value = ''
  fatal.value = false
  try {
    profile.value = await usersApi.fetchUserProfile(Number(props.id))
    following.value = profile.value.is_followed
    followerCount.value = profile.value.follower_count
    presence.track('profile', [Number(props.id)])
  } catch (e) {
    const apiError = parseApiError(e)
    error.value = apiError.message
    fatal.value = apiError.status === 404
  }
}

onMounted(load)

/**
 * 关注/取消关注:乐观更新(点下去立刻切态与改粉丝数),失败回滚并提示。
 * 关注是低风险动作,等网络往返再变灰会让整页像卡住。
 */
async function onToggleFollow() {
  if (followBusy.value) return
  const target = !following.value
  following.value = target
  followerCount.value += target ? 1 : -1
  followBusy.value = true
  notice.value = ''
  try {
    if (target) await usersApi.followUser(numericId.value)
    else await usersApi.unfollowUser(numericId.value)
    // 关注关系变了 → 广场「关注」tab 的列表必须失效,否则切回去还是旧列表
    // (1.0.9 记录的已知限制,批次 J 顺手补掉)
    useFollowingFeedStore()
      .load(true)
      .catch(() => {})
  } catch (e) {
    following.value = !target
    followerCount.value += target ? -1 : 1
    notice.value = parseApiError(e).message
  } finally {
    followBusy.value = false
  }
}

async function onReport(type: ReportType, detail: string) {
  reporting.value = false
  try {
    await moderationApi.reportUser(Number(props.id), type, detail)
    notice.value = '已收到举报,我们会尽快核实'
  } catch (e) {
    notice.value = parseApiError(e).message
  }
}

async function onBlock() {
  if (!window.confirm('拉黑后你们将互相看不到对方,确定吗?')) return
  notice.value = ''
  try {
    await moderationApi.blockUser(Number(props.id))
    notice.value = '已拉黑'
  } catch (e) {
    notice.value = parseApiError(e).message
  }
}
</script>

<template>
  <div class="user-profile">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <IconCaretLeft :size="22" />
      </button>
      <h1 class="ember-page-header__title">{{ headerTitle }}</h1>
      <div class="ember-page-header__right">
        <!-- 举报用「文字按钮」而不是图标:危险动作不该让人靠图标猜(§8.4) -->
        <EmberButton
          v-if="profile"
          class="user-profile__report"
          variant="text"
          size="md"
          @click="reporting = true"
        >
          举报
        </EmberButton>
      </div>
    </header>

    <section class="user-profile__body">
      <!-- 404 = 对方已不可见:说明原因、不给重试(重试只会再失败一次) -->
      <EmberEmpty
        v-if="error"
        class="user-profile__fatal"
        :illustration="ERROR_ART"
        :title="fatal ? '这位用户已经看不到了' : '没能加载出来'"
        :description="error"
      >
        <EmberButton
          v-if="!fatal"
          variant="primary"
          size="md"
          @click="load"
        >
          重试
        </EmberButton>
      </EmberEmpty>

      <template v-else-if="profile">
        <div class="ember-card user-profile__card">
          <div class="user-profile__head">
            <EmberAvatar
              :src="profile.photos[0]?.url ?? null"
              :name="profile.nickname"
              :size="96"
              :online="isOnline"
            />
            <div class="user-profile__headtext">
              <h2 class="user-profile__name">{{ profile.nickname || '神秘人' }}</h2>
              <p class="user-profile__meta">
                {{ profile.age ? `${profile.age} 岁 · ` : '' }}{{ profile.city || '未填城市' }}
              </p>
            </div>
          </div>

          <div class="user-profile__follow">
            <span class="user-profile__count">
              <b>{{ profile.following_count }}</b> 关注
            </span>
            <span class="user-profile__count">
              <b>{{ followerCount }}</b> 粉丝
            </span>
            <EmberButton
              class="user-profile__follow-button"
              :variant="following ? 'secondary' : 'primary'"
              size="md"
              :loading="followBusy"
              @click="onToggleFollow"
            >
              {{ following ? '已关注' : '关注' }}
            </EmberButton>
          </div>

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

          <!-- 只读照片格:同一组 `.ember-photo-grid*` 类,数据来自对方的 photos[] -->
          <div v-if="profile.photos.length" class="ember-photo-grid user-profile__photos">
            <figure
              v-for="(photo, index) in profile.photos"
              :key="photo.id"
              class="ember-photo-grid__item"
            >
              <img class="ember-photo-grid__img" :src="photo.url" :alt="`第 ${index + 1} 张照片`" />
            </figure>
          </div>

          <div class="user-profile__actions">
            <EmberButton
              class="user-profile__block"
              variant="danger"
              size="md"
              @click="onBlock"
            >
              拉黑
            </EmberButton>
          </div>
          <p v-if="notice" class="user-profile__notice">{{ notice }}</p>
        </div>
      </template>
    </section>

    <ReportDialog
      :open="reporting"
      target="user"
      @close="reporting = false"
      @submitted="onReport"
    />
  </div>
</template>

<style scoped>
.user-profile__body {
  /* 二级页内容区:水平内边距 20(spec §9.4) */
  padding: var(--space-20);
}
.user-profile__card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(520px, 52%, 720px);
  max-width: 100%;
  margin: 0 auto;
}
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
.user-profile__follow {
  display: flex;
  align-items: center;
  gap: var(--space-16);
  padding-block: var(--space-8);
  border-block: 1px solid var(--color-border-divider);
}
.user-profile__count {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.user-profile__count b {
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
}
.user-profile__follow-button {
  margin-left: auto;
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
.user-profile__actions {
  display: flex;
  gap: var(--space-12);
  padding-top: var(--space-4);
}
.user-profile__notice {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
