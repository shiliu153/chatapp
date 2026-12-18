<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberToast from '@/components/ember/EmberToast.vue'
import EmberBadge from '@/components/ember/EmberBadge.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useToast } from '@/composables/useToast'
import { useDevicesStore, type DeviceRow } from '@/stores/devices'

/**
 * 登录设备(W-5.5b page spec §3.4「设备管理」/ §4 / §5)。
 *
 * 口径全在后端(auth.md §1.6):`current` 由服务端给,当前端标「本机」且不给下线按钮;
 * 单端下线仍是「二次确认 → `DELETE /devices/{client_type}` → 该行消失 + Toast」,
 * 请求路径与失败处理**一字未改**。
 *
 * Ember 口径:
 * - 每行 `EmberSettingsTile`(**`static`**:行内控件是「下线」按钮,外壳不能又是 button)
 *   + `EmberBadge` 的文案变体标「本机」(spec §3.4 的「当前设备」标记);
 * - 「首次登录 / 最近活跃」并成副标题一行(`最近活跃 … · 首次登录 …`),
 *   `last_active_at == null` 时仍是「尚未在此端刷新过」,不印 null;
 * - 加载失败走 `EmberEmpty` 错误形态 + 「重试」(不用灰色图标占位)。
 *
 * 结果提示走 `EmberToast`(W-5.6b 把最后一批 `AppToast` 调用点一起换掉了)。
 */
const router = useRouter()
const store = useDevicesStore()
const toast = useToast()
const scrolled = usePageScrolled()
const error = ref('')
const busyType = ref<string | null>(null)
const logoutAllBusy = ref(false)

/** 错误态插画:与 App 侧同一批 unDraw 导出物(见 public/illustrations/README.md) */
const ERROR_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

onMounted(() => {
  void load()
})

async function load(): Promise<void> {
  error.value = ''
  try {
    await store.load()
  } catch (e) {
    error.value = parseApiError(e).message
  }
}

/** 二级页返回:直接打开链接时没有上一页,退回设置。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'settings' })
}

/**
 * 一键全端下线:两端会话版本各 +1、所有在线 IM 会话被踢,**当前端也会立刻失效**。
 *
 * 二次确认的文案要说清「包括你现在这一端」—— 单向操作没有撤销入口,含糊的确认框
 * 等于让人误以为只踢别人。成功后 store 走 `sessionEvents` 回登录页,这里不再跳转。
 */
async function onLogoutAll(): Promise<void> {
  if (!window.confirm('一键全端下线会让所有设备(App 与网页端)立即退出登录,包括你现在这一端。确定继续?')) {
    return
  }
  error.value = ''
  logoutAllBusy.value = true
  try {
    await store.logoutAll()
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    logoutAllBusy.value = false
  }
}

/**
 * 下线另一端的设备。
 * 该端令牌会立即失效、需要重新登录,属于不可恢复操作,所以走二次确认 ——
 * 与设置页「退出登录 / 注销账号」、我的动态删除同一套既有做法(`window.confirm`)。
 *
 * 当前端那一行没有按钮(见 store 的 `canLogout`);万一确认到当前端,
 * store 会走既有「清凭证回登录页」通道,这里不重复处理。
 */
async function onLogout(row: DeviceRow) {
  if (!window.confirm(`下线后${row.label}上的登录会立即失效,需要重新登录。确定下线?`)) return
  error.value = ''
  busyType.value = row.clientType
  try {
    await store.logout(row.clientType)
    toast.show(`已下线${row.label}`)
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    busyType.value = null
  }
}
</script>

<template>
  <div class="devices">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">登录设备</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="devices__body">
      <p class="devices__desc">这里能看到你在哪些端登录过,并单独把某一端下线</p>

      <!-- 加载失败:错误形态 + 重试(spec §5);失败信息就是后端文案 -->
      <EmberEmpty
        v-if="error && store.devices.length === 0"
        class="devices__load-error"
        :illustration="ERROR_ART"
        title="设备列表没能加载出来"
        :description="error"
      >
        <EmberButton variant="primary" size="md" @click="load">重试</EmberButton>
      </EmberEmpty>

      <div v-else-if="store.loading && store.devices.length === 0" class="devices__skeleton">
        <div class="devices__skeleton-row ember-skeleton" aria-hidden="true" />
        <div class="devices__skeleton-row ember-skeleton" aria-hidden="true" />
      </div>

      <template v-else>
        <!-- 动作失败(下线没成功):行还在,后端文案就地提示 -->
        <p v-if="error" class="devices__error" role="alert">{{ error }}</p>

        <div v-if="store.devices.length" class="ember-card devices__list">
          <EmberSettingsTile
            v-for="row in store.devices"
            :key="row.clientType"
            static
            :title="row.label"
            :subtitle="`${row.lastActiveText} · ${row.firstLoginText}`"
          >
            <EmberBadge
              v-if="row.current"
              class="devices__current"
              text="本机"
            />
            <EmberButton
              v-else
              class="devices__logout"
              variant="text"
              size="md"
              :loading="busyType === row.clientType"
              @click="onLogout(row)"
            >
              下线
            </EmberButton>
          </EmberSettingsTile>
        </div>

        <!-- 极少见:列表为空(spec §5 的纯文案变体) -->
        <EmberEmpty v-else title="只有一个设备在线" description="别的设备登录后会出现在这里" />

        <!-- 危险区:一键全端下线(spec §3.4 要求、W-5.5b 遗留 1;2026-12-08 拍板本期做) -->
        <section class="devices__danger">
          <p class="devices__danger-desc">
            一键全端下线会立即让所有端(App 与网页端)退出登录,包括你现在这一端。
          </p>
          <EmberButton
            class="devices__logout-all"
            variant="danger"
            size="md"
            :loading="logoutAllBusy"
            @click="onLogoutAll"
          >
            一键全端下线
          </EmberButton>
        </section>
      </template>
    </div>

    <EmberToast :text="toast.text.value" />
  </div>
</template>

<style scoped>
.devices {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.devices__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.devices__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.devices__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.devices__skeleton {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
}
/* 骨架行:形状按设置行(72 高 + 卡片圆角),呼吸由 `.ember-skeleton` 提供(W-5.6c) */
.devices__skeleton-row {
  height: 72px;
  border-radius: var(--radius-lg);
  background-color: var(--color-surface-sunken);
}
/* 行自带左右内边距,卡只负责圆角与层级 */
.devices__list {
  display: flex;
  flex-direction: column;
  padding: 0;
  overflow: hidden;
}
.devices__current {
  margin-left: var(--space-8);
}
/* 危险区:与上面的列表拉开一档,文字先用 status.danger 的说明色,按钮再强调一次 */
.devices__danger {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  padding-top: var(--space-8);
}
.devices__danger-desc {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.devices__logout-all {
  align-self: flex-start;
}
</style>
