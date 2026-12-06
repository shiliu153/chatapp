<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberToast from '@/components/ember/EmberToast.vue'
import IconArrowsClockwise from '@/components/icons/IconArrowsClockwise.vue'
import { useToast } from '@/composables/useToast'
import { useBotStore } from '@/stores/bot'

/**
 * 发现页顶部的 bot 卡片(P2 / T14;page spec `2026-12-06-bot-pages-spec.md` §3)。
 *
 * **为什么不进滑卡 deck**(page spec §2):bot 不是候选 —— deck 的两个动作(喜欢 / 跳过)
 * 对它有语义冲突,而绑定是 **tap** 不是 swipe;塞进去还会污染 `/discovery/*` 的「候选」语义,
 * 连带已经做好的额度、回退与撤销逻辑。所以它是 TopEntry 那一行**之上**独立的一整行卡片。
 *
 * 三态(§3.1):
 * | 状态 | 依据 | 形态 |
 * |---|---|---|
 * | 未绑定 | `bound: false` | 头像 56 + 名字 + tagline(1 行 ellipsis)+ 在线点 + 「开始聊天」 |
 * | 已绑定 | `bound: true` | 同上,tagline 换「继续你们的话题」,按钮「继续聊」 |
 * | 离线 | `online: false` | 在线点换 `text.tertiary` 小圆点,按钮「Ta 现在不在」且**禁用** |
 *
 * 结构上刻意**没有嵌套交互元素**:卡片是 `div`,里面三个平级的真 `button`
 * (主体 / 右侧文字按钮 / 换一个)。整块可点由「主体按钮吃掉头像与文字那一大片」实现,
 * 而不是把一个 `button` 套进另一个 `button`(非法 HTML,键盘与读屏会拿到两个互相覆盖的热区)。
 *
 * 离线时主体与文字按钮**都禁用**:这时候没有任何可做的动作,能点却什么都不发生比禁用更糟。
 * 「换一个」不禁用 —— 它换的是推荐,与当前这位在不在线无关。
 */
const store = useBotStore()
const router = useRouter()
/** 503 之类只在 Toast 里说一句,卡片保持原样(§3.3) */
const toast = useToast(2400)

// 挂载即拉:与 `LikesEntry` / `VisitsEntry` 同一套组织方式(入口组件自己负责取数)。
// `loadCard` 内部有「已经拉过就不重拉」的闸,所以发现页反复进出只发一次请求。
onMounted(() => {
  void store.loadCard()
})

// 注意:`defineStore` 的 setup 写法在组件里读出来已经**解包**了,所以这里是 `store.face`
// 而不是 `store.face.value`(与 `LikesEntry` 读 `store.count` 同理)。
const face = computed(() => store.face)
const name = computed(() => face.value?.name ?? 'Ta')
const tagline = computed(() => (store.bound ? '继续你们的话题' : (store.preview?.tagline ?? '')))
/** 在线:未绑定看预览的 `online`;已绑定没有 `online` 字段,按在线渲染 */
const online = computed(() => store.preview?.online ?? true)
const offline = computed(() => !online.value)
const actionText = computed(() => {
  if (offline.value) return 'Ta 现在不在'
  return store.bound ? '继续聊' : '开始聊天'
})

/**
 * 主体按钮的读屏名(page spec §3.4):`<名字>，<tagline>，在线`。
 * 颜色不是唯一线索(Ember §8.4):离线时按钮文案本身就说「Ta 现在不在」。
 */
const mainLabel = computed(() =>
  [name.value, tagline.value, online.value ? '在线' : '不在线'].filter(Boolean).join('，'),
)

/** 点卡片 / 点右侧文字按钮:未绑定 → 绑定再进会话;已绑定 → 直接进会话(不发请求)。 */
async function onOpen(): Promise<void> {
  if (offline.value || store.binding) return
  try {
    const userId = await store.startChat()
    await router.push({ name: 'chat', params: { peerId: `u${userId}` } })
  } catch (e) {
    const error = parseApiError(e)
    // 503 = IM 不可用(后端整笔回滚):页面只弹一句 Toast,卡片不动
    toast.show(error.status === 503 ? 'Ta 现在有点忙，稍后再试' : error.message)
  }
}

/** 「换一个」:只换推荐,不建绑定(§3.3);失败留旧卡片 + Toast。 */
async function onShuffle(): Promise<void> {
  if (store.skipping || store.skipBlocked) return
  try {
    await store.shuffle()
  } catch (e) {
    toast.show(parseApiError(e).message)
  }
}
</script>

<template>
  <!-- 40303(原型池为空)= 整行不渲染:不摆一个空卡片占位(§3.3「空」) -->
  <div v-if="!store.cardHidden" class="bot-card-slot">
    <!-- 加载:同形状骨架(surface.sunken + 呼吸,§3.3) -->
    <div
      v-if="store.cardLoading"
      class="bot-card bot-card--skeleton ember-skeleton"
      data-test="bot-card-skeleton"
      aria-hidden="true"
    />

    <!-- 错误:只占卡片位置 + 一行 status.danger 文案 + 「重试」,发现页主体照常可用(§3.3) -->
    <div v-else-if="store.cardError" class="bot-card bot-card--error" role="alert">
      <p class="bot-card__error">{{ store.cardError }}</p>
      <EmberButton variant="text" data-test="bot-card-retry" @click="store.loadCard(true)">
        重试
      </EmberButton>
    </div>

    <div v-else-if="face" class="bot-card" data-test="bot-card">
      <button
        type="button"
        class="bot-card__main"
        data-test="bot-card-main"
        :disabled="offline"
        :aria-label="mainLabel"
        @click="onOpen"
      >
        <EmberAvatar
          :src="face.avatar_url"
          :name="name"
          :size="56"
          :online="online"
        />
        <span class="bot-card__text">
          <span class="bot-card__name">{{ name }}</span>
          <span class="bot-card__tagline">{{ tagline }}</span>
        </span>
      </button>

      <button
        type="button"
        class="bot-card__action"
        :class="{ 'bot-card__action--offline': offline }"
        data-test="bot-card-action"
        :disabled="offline || store.binding"
        @click="onOpen"
      >
        {{ actionText }}
      </button>

      <!-- 「换一个」:纯图标按钮,必须有 aria-label(§3.4);已绑定没有「换一个」(后端不换人) -->
      <button
        v-if="!store.bound"
        type="button"
        class="bot-card__shuffle"
        data-test="bot-card-shuffle"
        aria-label="换一个推荐"
        :disabled="store.skipBlocked || store.skipping"
        @click="onShuffle"
      >
        <IconArrowsClockwise :size="20" />
      </button>
    </div>
  </div>

  <EmberToast :text="toast.text.value" />
</template>

<style scoped>
/*
 * 卡片形态(page spec §3.2):整宽一行、高 76、`surface.card` + `radius.lg` + `elev.1`、内边距 16。
 * 浅色的阴影与深色的描边都由 `.ember-card` 的变量给出(§5.3 深色不用阴影)——
 * 这里只补「一行」的几何(76 是 page spec 直接给的定值,与设置行的 68 是两个场景)。
 */
.bot-card {
  display: flex;
  align-items: center;
  gap: var(--space-8);
  width: 100%;
  min-height: 76px;
  padding: var(--space-12) var(--space-16);
  border: 1px solid var(--ember-card-border);
  border-radius: var(--radius-lg);
  background-color: var(--color-surface-card);
  box-shadow: var(--ember-card-shadow);
}
.bot-card--skeleton {
  border-color: transparent;
  background-color: var(--color-surface-sunken);
  box-shadow: none;
}
.bot-card--error {
  gap: var(--space-12);
  min-height: auto;
  padding: var(--space-12) var(--space-16);
}

/* 主体:头像 + 文字那一大片,整块可点(热区高度 = 卡片高度 ≥ 48) */
.bot-card__main {
  display: flex;
  flex: 1;
  align-items: center;
  gap: var(--space-12);
  min-width: 0;
  min-height: var(--size-touch-app); /* 48:卡片整块可点的热区下限(§3.4) */
  padding: 0;
  border: 0;
  background: none;
  color: inherit;
  text-align: start;
  cursor: pointer;
  transition: transform var(--ember-duration-fast) var(--ember-ease-fast);
}
.bot-card__main:not(:disabled):active {
  transform: scale(var(--ember-card-press-scale)); /* 可点卡片按压 .98(§3.2) */
}
.bot-card__main:disabled {
  cursor: not-allowed;
}
.bot-card__main:focus-visible,
.bot-card__action:focus-visible,
.bot-card__shuffle:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.bot-card__text {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  min-width: 0;
}
.bot-card__name {
  /* page spec §3.1 写的是「`title` 档 15/w600」:15 这个值在 Ember 字阶里是 `body`,
     w600 补上强调(§4.2 的 `title` 档是 24,卡片里放不下,也与 App 侧同口径) */
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
/* tagline / 「继续你们的话题」:1 行 ellipsis(page spec §3.1) */
.bot-card__tagline {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 右侧文字按钮(§8.2「文字按钮」:brand 15/w600、无底;热区 44) */
.bot-card__action {
  flex: none;
  min-width: var(--size-touch-web);
  min-height: var(--size-touch-web);
  padding-inline: var(--space-8);
  border: 0;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-brand-default);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-body);
  cursor: pointer;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.bot-card__action:not(:disabled):hover {
  background-color: var(--color-surface-sunken);
}
/* 禁用态(§8.3):底 surface.sunken / 字 text.tertiary / 无按压反馈 */
.bot-card__action:disabled {
  background-color: var(--color-surface-sunken);
  color: var(--color-text-tertiary);
  cursor: not-allowed;
}

/* 「换一个」:纯图标,热区 44(§3.2 / §3.4) */
.bot-card__shuffle {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  padding: 0;
  border: 0;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-text-tertiary);
  cursor: pointer;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.bot-card__shuffle:not(:disabled):hover {
  background-color: var(--color-surface-sunken);
}
.bot-card__shuffle:disabled {
  color: var(--color-text-tertiary);
  cursor: not-allowed;
  opacity: 0.4; /* 唯一一处纯透明度:攒满 32 个后的「换完了」,文字无法表达这一格 */
}

.bot-card__error {
  flex: 1;
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}

/* 减弱动态效果:取消位移与缩放(§7.3;弹簧在 Web 侧映射见 §7.4) */
@media (prefers-reduced-motion: reduce) {
  .bot-card__main:not(:disabled):active {
    transform: none;
  }
  .bot-card__main,
  .bot-card__action,
  .bot-card__shuffle {
    transition-duration: var(--motion-reduced-duration-ms);
    transition-timing-function: linear;
  }
}
</style>
