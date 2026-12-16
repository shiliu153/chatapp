<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import EmberSwitch from '@/components/ember/EmberSwitch.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import IconSignOut from '@/components/icons/IconSignOut.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useBotStore } from '@/stores/bot'
import { useChatStore } from '@/stores/chat'
import { useProfileStore } from '@/stores/profile'
import { useSessionStore } from '@/stores/session'
import { useThemeStore, type ThemeMode } from '@/stores/theme'
import { loadSendKeyMode, saveSendKeyMode, type SendKeyMode } from '@/features/chat/send-key'
import { useToast } from '@/composables/useToast'
import EmberToast from '@/components/ember/EmberToast.vue'
import EndBindingDialog from '@/features/bot/EndBindingDialog.vue'
import DeleteAccountDialog from './DeleteAccountDialog.vue'

/**
 * 设置(W-5.5b page spec §3.4 / §4 / §5;二级页 shell = 规范 §9.4)。
 *
 * 只换皮:入口清单、跳转目标、隐身浏览的 PATCH 口径(`visits_hidden`)、外观三档、
 * 退出 / 注销的先后顺序(先登出 IM 再清本地会话)**一行未改**。
 *
 * Ember 口径:
 * - 顶栏 `.ember-page-header`(高 52、返回 `caret-left` 22、标题 17/w600 居中、
 *   滚动加 `border.divider` 下边线,状态来自 `usePageScrolled`);
 * - 分组标题 `caption` 13 `text.tertiary` w600;每组一口 `.ember-card`,行是
 *   `EmberSettingsTile`(行高 68–76、`border.divider` 分隔、右侧 `caret-right`);
 * - 隐身浏览 = `EmberSettingsTile`(**`static`**:行内控件是开关,外壳不能再是 button,
 *   否则就是 button 套 input)+ `EmberSwitch`;开关的可见文字标签就是行标题,
 *   `hideLabel` 只隐藏重复的那一份,语义仍读「隐身浏览」;
 * - 外观 = `EmberSegmented` 三档(spec §8 第 6 条保留原样,`[data-theme]` 链路不动);
 * - 注销 / 退出 = 危险描边按钮,共用底部一张卡(与 App 侧同位置:危险动作留在上方一屏内);
 * - 感情 bot(P2 / T14)= 独立一组,只在有绑定时出现:`EmberSettingsTile` 进记忆页 +
 *   危险文字按钮「结束这段会话」(`EndBindingDialog`,勾选即 `?purge=1`)。
 *
 * 二级页**不再自绘大标题**:§9.4 的 shell 已经把页面名放在顶栏(17/w600 居中),
 * 正文再排一个 24 Fraunces 的「设置」= 同一句话写两遍。标题类名 `settings__title`
 * 挂在顶栏 h1 上,e2e 的「深链刷新不 404」仍按它判可见。
 *
 * 列表行**不配图标**:`components/icons/` 现在只有 Phosphor 的一个子集(W-5.5a 按
 * page spec §3.2 只补了 `caret-right` / `pencil-simple` / `sign-out`),12 个入口里有 4 个
 * 找不到对得上的字形 —— 一半有图标一半没有比整齐地不配更难看,也不该临时画几个不准确的
 * SVG 凑数。`EmberSettingsTile` 的 `icon` 槽还在,后续补图标直接加。
 */
const router = useRouter()
const session = useSessionStore()
const chat = useChatStore()
/**
 * 感情 bot(P2 / T14,page spec 2026-12-06 §5):设置页给两个入口 —— 「Ta 的记忆」进记忆页,
 * 「结束这段会话」走 `DELETE /bots/bind`(可勾选 `?purge=1`)。没绑定时整组不渲染:
 * 把一个注定 40304 的按钮摆在设置里,比不摆更差。
 */
const bot = useBotStore()
const toast = useToast(2000)
const endOpen = ref(false)
const endBusy = ref(false)
const endError = ref('')
const profile = useProfileStore()
const theme = useThemeStore()

const scrolled = usePageScrolled()

/** 外观三选一(与 App 侧「跟随系统 / 浅色 / 深色」同一组文案)。 */
const themeOptions: { value: ThemeMode; label: string }[] = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
]

/** 发送键偏好(功能 29):Enter 发送(默认)/ Ctrl(⌘)+Enter 发送。纯本地偏好,存 localStorage。 */
const sendKeyOptions: { value: SendKeyMode; label: string }[] = [
  { value: 'enter', label: 'Enter 发送' },
  { value: 'mod-enter', label: 'Ctrl+Enter 发送' },
]
const sendKeyMode = ref<SendKeyMode>(loadSendKeyMode())
function setSendKeyMode(mode: SendKeyMode): void {
  sendKeyMode.value = mode
  saveSendKeyMode(mode)
}

const deleteOpen = ref(false)
const deleteError = ref('')
const deleting = ref(false)
const toggleError = ref('')
const togglingVisits = ref(false)
/**
 * 乐观值:`null` = 跟随 store。
 *
 * 为什么页面要自己持一份而不是只用 `profile.profile.visits_hidden`:
 * 原生 `input[type=checkbox]` 的 `checked` 由浏览器在点击时直接翻掉,而受控渲染只在
 * **绑定的值变了** 才回写 —— 保存失败时「服务端值仍是 false」与「点击前仍是 false」
 * 是同一个值,Vue 就不会回写,开关会停在「开」上,看起来像保存成功了。
 * 所以点击先写乐观值(true),失败再清掉(null)让开关跟着 store 回滚。
 */
const visitsHiddenOptimistic = ref<boolean | null>(null)
const visitsHidden = computed(
  () => visitsHiddenOptimistic.value ?? profile.profile?.visits_hidden ?? false,
)

onMounted(() => {
  if (!profile.profile) profile.load()
  // 「感情 bot」那一组要按绑定态决定渲不渲染;失败就当没绑定(不打扰设置页其他部分)
  void bot.ensureCard().catch(() => {})
})

/** 二级页返回:直接打开链接时没有上一页,退回「我」—— 返回键不能点了没反应。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'mine' })
}

/**
 * 隐身浏览:先写乐观值(点击立刻切态),再发 PATCH。
 *
 * 成功 → 清掉乐观值(store 里已经是服务端返回的真值);失败 → 同样清掉,
 * 开关自动回落到 store 的值(即回滚),错误条给出后端文案。
 */
async function toggleVisitsHidden(next: boolean) {
  if (togglingVisits.value) return
  togglingVisits.value = true
  toggleError.value = ''
  visitsHiddenOptimistic.value = next
  try {
    await profile.save({ visits_hidden: next })
  } catch (e) {
    toggleError.value = parseApiError(e).message
  } finally {
    visitsHiddenOptimistic.value = null
    togglingVisits.value = false
  }
}

const groups = [
  {
    title: '账号与隐私',
    entries: [
      { name: 'profile-edit', label: '编辑资料' },
      { name: 'preference', label: '想找的人' },
      { name: 'my-posts', label: '我的动态' },
      { name: 'favorites', label: '我的收藏' },
      { name: 'settings-blocks', label: '黑名单' },
      { name: 'settings-devices', label: '登录设备' },
      { name: 'stats', label: '我的数据' },
      { name: 'settings-notifications', label: '通知设置' },
    ],
  },
  {
    title: '帮助与关于',
    entries: [
      { name: 'settings-feedback', label: '意见反馈' },
      { name: 'settings-about', label: '关于' },
      { name: 'legal-agreement', label: '用户协议' },
      { name: 'legal-privacy', label: '隐私政策' },
    ],
  },
] as const

/** 「结束这段会话」:Dialog 里勾了「同时清空 Ta 的记忆」就带 `?purge=1` */
async function onEndBinding(purge: boolean) {
  endBusy.value = true
  endError.value = ''
  try {
    await bot.endBinding({ purge })
  } catch (e) {
    endError.value = parseApiError(e).message
    endBusy.value = false
    return
  }
  endBusy.value = false
  endOpen.value = false
  toast.show('已结束这段会话')
}

async function onLogout() {
  if (!window.confirm('确定退出登录?')) return
  // 顺序不能反:先登出 IM,再清本地会话(否则 IM 还挂着旧账号的长连接)
  await chat.close().catch(() => {})
  await session.logout()
  await router.push({ name: 'login' })
}

function onDeleteAccount() {
  if (
    !window.confirm(
      '注销后,你的资料、照片、配对关系、聊天关系与回声动态将被永久删除,且无法恢复。确定继续?',
    )
  ) {
    return
  }
  deleteError.value = ''
  deleteOpen.value = true
}

/**
 * 二次确认通过 → 交给 `DELETE /users/me`。失败时**不关弹窗**(spec §5「注销失败」):
 * 错误文案落在 Dialog 内,已填的手机号保留,用户可以直接重试页面。
 */
async function onDeleteSubmitted(phone: string) {
  deleting.value = true
  deleteError.value = ''
  try {
    await session.deleteAccount(phone)
  } catch (e) {
    deleteError.value = parseApiError(e).message
    deleting.value = false
    return
  }
  deleting.value = false
  deleteOpen.value = false
  // 顺序与 onLogout 一致:先登出 IM,再清本地会话
  await chat.close().catch(() => {})
  await session.logout()
  await router.push({ name: 'login' })
}
</script>

<template>
  <div class="settings">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <IconCaretLeft :size="22" />
      </button>
      <h1 class="ember-page-header__title settings__title">设置</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="settings__body">
      <section v-for="(group, index) in groups" :key="group.title" class="settings__group">
        <h2 class="settings__group-title">{{ group.title }}</h2>
        <nav class="ember-card settings__list" :aria-label="group.title">
          <EmberSettingsTile
            v-for="entry in group.entries"
            :key="entry.name"
            :title="entry.label"
            :to="{ name: entry.name }"
          />

          <!-- 隐身浏览:第一组最后一行(与迁移前位置一致)。行内控件是开关 → 外壳 static,
               开关的可见文字标签由行标题承担 -->
          <EmberSettingsTile
            v-if="index === 0"
            static
            title="隐身浏览"
            subtitle="别人看不到你最近访问过谁"
          >
            <EmberSwitch
              class="settings__switch"
              :model-value="visitsHidden"
              label="隐身浏览"
              hide-label
              :busy="togglingVisits"
              @update:model-value="toggleVisitsHidden"
            />
          </EmberSettingsTile>
        </nav>
        <!-- 保存失败:卡片内错误条(spec §5),开关回滚到服务端值(store 只有 PATCH 成功才写) -->
        <p v-if="index === 0 && toggleError" class="settings__error" role="alert">
          {{ toggleError }}
        </p>
      </section>

      <!-- 外观(F-3):三态分段控件,与 App 设置页的「外观」行同口径 -->
      <section class="settings__group">
        <h2 class="settings__group-title">外观</h2>
        <div class="ember-card settings__appearance">
          <EmberSegmented
            :options="themeOptions"
            :model-value="theme.mode"
            label="外观"
            @update:model-value="theme.setMode"
          />
        </div>
      </section>

      <!-- 聊天(功能 29):网页端发送键偏好,Enter 发送 / Ctrl(⌘)+Enter 发送 -->
      <section class="settings__group">
        <h2 class="settings__group-title">聊天</h2>
        <div class="ember-card settings__send-key">
          <EmberSegmented
            :options="sendKeyOptions"
            :model-value="sendKeyMode"
            label="发送键"
            @update:model-value="setSendKeyMode"
          />
        </div>
      </section>

      <!-- 感情 bot(P2 / T14):只在有绑定时出现,两个入口都指向记忆页 / 结束会话 -->
      <section v-if="bot.bound" class="settings__group">
        <h2 class="settings__group-title">感情 bot</h2>
        <nav class="ember-card settings__list" aria-label="感情 bot">
          <EmberSettingsTile
            title="Ta 的记忆"
            :subtitle="bot.instance?.name ? `看看 ${bot.instance.name} 记住了什么` : '看看 Ta 记住了什么'"
            :to="{ name: 'bot-memories' }"
          />
        </nav>
        <div class="settings__bot-end">
          <EmberButton variant="text" data-test="settings-bot-end" @click="endOpen = true">
            结束这段会话
          </EmberButton>
        </div>
      </section>

      <!-- 危险动作留在上方一屏内(与 App 侧同位置) -->
      <div class="ember-card settings__danger">
        <EmberButton
          class="settings__delete"
          variant="danger"
          size="lg"
          block
          @click="onDeleteAccount"
        >
          注销账号
        </EmberButton>
        <EmberButton
          class="settings__logout"
          variant="danger"
          size="lg"
          block
          @click="onLogout"
        >
          <IconSignOut :size="20" />
          退出登录
        </EmberButton>
      </div>
    </div>

    <EndBindingDialog
      :open="endOpen"
      :busy="endBusy"
      :error="endError"
      :bot-name="bot.instance?.name ?? 'Ta'"
      @close="endOpen = false"
      @confirm="onEndBinding"
    />

    <EmberToast :text="toast.text.value" />

    <DeleteAccountDialog
      :open="deleteOpen"
      :busy="deleting"
      :error="deleteError"
      @close="deleteOpen = false"
      @submitted="onDeleteSubmitted"
    />
  </div>
</template>

<style scoped>
.settings {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.settings__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-24);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.settings__group {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
}
.settings__group-title {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-caption);
}
/* 列表卡:行自带左右内边距,卡只负责圆角与层级 —— 再套 20 会让每行缩进去 */
.settings__list {
  display: flex;
  flex-direction: column;
  padding: 0;
  overflow: hidden;
}
.settings__appearance {
  display: flex;
}
.settings__send-key {
  display: flex;
}
.settings__danger {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  padding: var(--space-16);
}
.settings__bot-end {
  display: flex;
  justify-content: center;
}
.settings__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
