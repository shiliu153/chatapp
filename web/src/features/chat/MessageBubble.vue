<script setup lang="ts">
/**
 * 一条消息的气泡(文本 / 图片 / 语音 / 贴纸 / 引用 / 系统灰条)。
 *
 * W-5.4b 只换视觉:**业务逻辑一行未改**(已读口径、重发入口、多选可勾判定、本地文件失效的
 * 说明、引用快照都原样保留),视觉取值逐格对 Ember spec §8.2「消息气泡」/ §8.3「气泡」:
 *
 * | 状态 | 取值 |
 * |---|---|
 * | 自己 | `brand.default` 实底 + **`brand.on` 字**(深色下 brand 是亮橙,白字不过对比度) |
 * | 对方 | `surface.card` 实底 + `text.primary` 字;靠头像侧上角收成 6 |
 * | 发送中 | 气泡保持,右下角 12 转圈(**不显示时间**);文案「发送中… / 转码中…」保留 |
 * | 失败 | 气泡左侧 `status.danger` 感叹号 + 点按重发(不静默丢弃) |
 * | 选中(批量) | 2px `brand.default` 描边,**不放大**(放大等于布局跳动) |
 *
 * 几何(`radius.md` / 内边距 12/16)与两向底色都落在共用的 `.ember-bubble` 类里
 * (`src/styles/ember-components.css`),这里只排「勾选圈 + 头像 + 气泡」这一行。
 */
import { computed } from 'vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import { PhCheck, PhDotsThree, PhWarning } from '@phosphor-icons/vue'
import MessageImage from './MessageImage.vue'
import MessageVoice from './MessageVoice.vue'
import { stickerById, UNKNOWN_STICKER_LABEL } from './stickers'
import { CHAT_IMAGE_LOCAL_GONE_TEXT } from '@/im/self/image'
import { ChatMessageKind } from '@/im/types'
import type { ChatMessage } from '@/im/types'

const props = withDefaults(
  defineProps<{
    message: ChatMessage
    peerName?: string
    peerAvatar?: string | null
    localFile?: File | null
    /** 搜索定位命中:短暂高亮(见 ChatPage focusMessage) */
    hit?: boolean
    /** 对端已读这条(只对我方消息有意义,由 ChatPage 用 peerReadSeq 比较得出) */
    isRead?: boolean
    /** 是否支持已读回执(不支持时宁可不显示,也不要假状态) */
    readReceiptEnabled?: boolean
    /** 多选模式(批次 T):顶栏已切到「已选 N 条」,点气泡本体 = 切换勾选 */
    selecting?: boolean
    /** 这条能否勾选(已撤回 / 发送中 / 系统灰条不行,见 `select.ts`) */
    selectable?: boolean
    /** 当前是否被勾选 */
    selected?: boolean
  }>(),
  {
    peerName: '',
    peerAvatar: null,
    localFile: null,
    hit: false,
    isRead: false,
    readReceiptEnabled: false,
    selecting: false,
    selectable: false,
    selected: false,
  },
)
const emit = defineEmits<{
  retry: []
  openImage: [ChatMessage]
  menu: [MouseEvent]
  /** 点了气泡上方的引用块:跳到被引用的原消息(批次 L-2) */
  jumpQuote: [number]
  /** 多选模式下点了气泡本体:切换勾选(批次 T) */
  select: []
}>()

/**
 * 点气泡本体。
 *
 * 只有多选模式 + 这条可勾时才吃这一下:平时点气泡没有任何行为(不关菜单、不展开),
 * 所以不能无条件 `@click` —— 那会把图片点击、引用块点击一起挡掉。
 */
function onBodyClick(): void {
  if (props.selecting && props.selectable) emit('select')
}

/**
 * 我方消息的已读标记。
 *
 * 口径与 App 一致:
 * - 失败交给「重发」按钮,发送中显示转圈 +「发送中…」,这两种情况不显示已读;
 * - **未读不写字**(微信口径):一屏十几条都挂「未读」是纯噪声,而且区分不了
 *   「已送达未读 / 没送达」;有没有「已读」两个字本身就是未读的信号;
 * - 不支持已读回执时一律不显示。
 */
const showRead = computed(
  () =>
    props.readReceiptEnabled &&
    props.isRead &&
    props.message.isSelf &&
    !props.message.isPending &&
    !props.message.isFailed &&
    !props.message.isRevoked,
)

const isNotice = computed(
  () =>
    props.message.kind === ChatMessageKind.matchNotice ||
    props.message.kind === ChatMessageKind.banNotice,
)
const isImage = computed(() => props.message.kind === ChatMessageKind.image)
const isVoice = computed(() => props.message.kind === ChatMessageKind.voice)
/**
 * 发送中的文案。
 *
 * 语音上传被 202 受理后要等服务端转码(M-3),这段等待与「正在发送」不是一回事:
 * 同一个 loading 位,文案换成「转码中…」,用户才知道为什么还没发出去。
 * 转圈只是「在等」的信号,文案是它的语义备份(§8.4「颜色/动画不是唯一线索」)。
 */
const pendingLabel = computed(() => (props.message.voiceTranscoding ? '转码中…' : '发送中…'))
const isUnsupported = computed(() => props.message.kind === ChatMessageKind.other)
/** 贴纸(批次 J):资源在本地,未知 id 降级成「[贴纸]」文本 */
const isSticker = computed(() => props.message.kind === ChatMessageKind.sticker)
const sticker = computed(() => stickerById(props.message.stickerId))

/**
 * 引用块(批次 L-2):摘要来自**服务端快照**(`message.ref`),客户端不自己拼。
 *
 * 没有引用时服务端根本不下发 `ref` 键,所以这里整块都不渲染 —— 老消息、
 * 老服务端都不会因此多出一个空框。
 */
const quote = computed(() => props.message.ref ?? null)
/** 引用块的署名:同一会话只有两个人,不是对端就是我。 */
const quoteSender = computed(() => {
  const current = quote.value
  if (!current) return ''
  return current.from === props.message.peerId ? props.peerName || '对方' : '我'
})
/** 引用块的摘要:已撤回只显示「消息已撤回」,不显示原文。 */
const quoteText = computed(() => {
  const current = quote.value
  if (!current) return ''
  if (current.revoked) return '消息已撤回'
  return current.text || '[消息]'
})
</script>

<template>
  <!-- 撤回:居中弱化,不显示原内容 -->
  <p
    v-if="props.message.isRevoked"
    class="message-bubble message-bubble--notice"
    :class="{ 'message-bubble--hit': props.hit }"
    :data-msg-id="props.message.msgId"
  >
    {{ props.message.isSelf ? '你撤回了一条消息' : '对方撤回了一条消息' }}
  </p>

  <!-- 系统灰条:居中 pill,不属于任何一方 -->
  <p
    v-else-if="isNotice"
    class="message-bubble message-bubble--notice"
    :class="{ 'message-bubble--hit': props.hit }"
    :data-msg-id="props.message.msgId"
  >
    {{ props.message.text }}
  </p>

  <div
    v-else
    class="message-bubble"
    :class="[
      props.message.isSelf ? 'message-bubble--self' : 'message-bubble--peer',
      {
        'message-bubble--hit': props.hit,
        'message-bubble--selecting': props.selecting,
      },
    ]"
    :data-msg-id="props.message.msgId"
    @click="onBodyClick"
    @contextmenu.prevent="$emit('menu', $event)"
  >
    <!-- 多选勾选圈(批次 T):只有可勾的消息才出现,不可勾的留等宽空位保持对齐。
         「选中」的描边只是颜色,所以同时给勾号 —— 颜色不是唯一线索(§8.4)。 -->
    <span
      v-if="props.selecting"
      class="message-bubble__check"
      :class="{
        'message-bubble__check--on': props.selected,
        'message-bubble__check--off': !props.selectable,
      }"
      :data-testid="props.selectable ? 'select-check' : 'select-check-disabled'"
      aria-hidden="true"
    >
      <PhCheck
        v-if="props.selected"
        :size="12"
        weight="bold"
        aria-hidden="true"
      />
    </span>

    <!-- 气泡头像:40 对齐 App 的气泡头像 avatarMd(§8.2 头像六档里的 40;32 比 App 偏小) -->
    <EmberAvatar
      v-if="!props.message.isSelf"
      :src="props.peerAvatar"
      :name="props.peerName"
      :size="40"
    />

    <div class="message-bubble__stack">
      <!-- 引用块在气泡**上方**:它是「我在回应什么」,不该抢正文的视线 -->
      <button
        v-if="quote"
        type="button"
        class="message-bubble__quote"
        data-testid="quote-block"
        @click="$emit('jumpQuote', quote.msgId)"
      >
        <span class="message-bubble__quote-name">{{ quoteSender }}</span>
        <span
          class="message-bubble__quote-text"
          :data-testid="quote.revoked ? 'quote-revoked' : undefined"
        >
          {{ quoteText }}
        </span>
      </button>
      <div
        class="ember-bubble message-bubble__body"
        :class="[
          props.message.isSelf ? 'ember-bubble--self' : 'ember-bubble--peer',
          {
            'message-bubble__body--sticker': isSticker,
            'message-bubble__body--media': isImage,
            'ember-bubble--selected': props.selecting && props.selected,
          },
        ]"
      >
        <img
          v-if="isSticker && sticker"
          class="message-bubble__sticker"
          :src="sticker.src"
          :alt="sticker.label"
          :data-testid="`sticker-${sticker.id}`"
        />
        <span v-else-if="isSticker" class="message-bubble__text" data-testid="sticker-unknown">
          {{ UNKNOWN_STICKER_LABEL }}
        </span>
        <MessageImage
          v-else-if="isImage"
          :message="props.message"
          :local-file="props.localFile"
          @open="$emit('openImage', props.message)"
        />
        <MessageVoice
          v-else-if="isVoice"
          :url="props.message.voiceUrl ?? null"
          :duration-ms="props.message.voiceDurationMs ?? 0"
          :tone="props.message.isSelf ? 'self' : 'peer'"
        />
        <span v-else-if="isUnsupported" class="message-bubble__text">[暂不支持的消息类型]</span>
        <span v-else class="message-bubble__text">{{ props.message.text }}</span>

        <!-- 失败:左侧感叹号(status.danger)+「重发」文字,两个线索一起给(§8.4) -->
        <span
          v-if="props.message.isFailed && !props.message.localFileGone"
          class="message-bubble__failed"
        >
          <PhWarning :size="16" aria-hidden="true" />
        </span>
        <button
          v-if="props.message.isFailed && !props.message.localFileGone"
          type="button"
          class="message-bubble__retry"
          @click="$emit('retry')"
        >
          重发
        </button>
        <!--
          本地文件已失效(410 号单):不画「重发」按钮 —— 再点也只会再抛一次同一句话。
          改成写明原因,让用户知道该重新选图,而不是反复点一个永远没反应的按钮。
        -->
        <span
          v-else-if="props.message.localFileGone"
          class="message-bubble__gone"
          data-testid="local-file-gone"
        >
          {{ CHAT_IMAGE_LOCAL_GONE_TEXT }}
        </span>
        <!-- 发送中:右下 12 转圈 + 文案(不显示时间,spec §8.3「气泡 loading」) -->
        <template v-else-if="props.message.isPending">
          <span class="message-bubble__spinner" aria-hidden="true" />
          <span class="message-bubble__pending">{{ pendingLabel }}</span>
        </template>
      </div>
    </div>

    <!-- 已读:气泡外独立一条(与 App 一致:自己气泡左侧的小字)。
         DOM 在 `.message-bubble__stack` 之后、普通 order(0):自己那侧是 row-reverse,
         所以它落在气泡**左侧**;`__more` 的 `order: -1` 仍把它翻在最右。 -->
    <span v-if="showRead" class="message-bubble__read" data-testid="chat-read">已读</span>

    <!-- 悬停出现的 ⋯:在气泡右侧(与右键菜单是同一组件、同一入口函数,spec §6.4)。
         自己的消息是 row-reverse,由 `.message-bubble--self .message-bubble__more` 的负 order 翻回最右。
         热区 44(§8.4),图标本体 20;垂直方向用负外边距抵消,免得把行高压起来。 -->
    <button
      v-if="!props.selecting"
      type="button"
      class="message-bubble__more"
      aria-label="消息操作"
      @click="$emit('menu', $event)"
    >
      <PhDotsThree :size="20" aria-hidden="true" />
    </button>
  </div>
</template>

<style scoped>
/* 整行:勾选圈 + 头像 + 气泡。最大宽 72% 设在**整行**上而不是气泡上 ——
   气泡自己的百分比会落在「由内容撑出来的」父级宽度上,越算越宽(见 `.ember-bubble` 注释)。 */
.message-bubble {
  display: flex;
  align-items: center;
  gap: var(--space-8);
  max-width: var(--ember-bubble-max-ratio);
}
.message-bubble--peer {
  align-self: flex-start;
}
.message-bubble--self {
  align-self: flex-end;
  flex-direction: row-reverse;
}
/* 多选模式:勾选圈放在最外侧(自己的消息在右、对方的在左) */
.message-bubble--selecting {
  cursor: pointer;
}
.message-bubble__check {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  /* 未选中的圈取 text.tertiary 而不是 border.divider:深色下后者几乎看不见(踩坑手册) */
  border: 1px solid var(--color-text-tertiary);
  border-radius: var(--radius-pill);
  color: var(--color-brand-on);
}
.message-bubble__check--on {
  border-color: var(--color-brand-default);
  background-color: var(--color-brand-default);
}
/* 不可勾的消息(已撤回 / 系统灰条)留空位,但去掉可点的暗示 */
.message-bubble__check--off {
  border-style: dashed;
  opacity: 0.4;
}
/* 引用块 + 气泡:竖排,自己的消息靠右对齐 */
.message-bubble__stack {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-8);
  min-width: 0;
}
.message-bubble--self .message-bubble__stack {
  align-items: flex-end;
}
/* 引用块:左侧 2px 主色竖条 + `surface.sunken` 底(spec §3.4「引用条」) */
.message-bubble__quote {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-4);
  max-width: 100%;
  padding: var(--space-8) var(--space-12);
  border: none;
  border-left: 2px solid var(--color-brand-default);
  border-radius: var(--radius-xs);
  background-color: var(--color-surface-sunken);
  text-align: left;
  cursor: pointer;
}
.message-bubble__quote-name {
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  color: var(--color-brand-default);
}
.message-bubble__quote-text {
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 气泡内一行:正文 + 右侧的状态位(转圈 / 重发;已读不在这里,见下方 `__read`)。 */
.message-bubble__body {
  display: flex;
  align-items: center;
  gap: var(--space-8);
  max-width: 100%;
}
/* 贴纸与图片:**不套气泡底色与内边距** —— 它们自带圆角,再包一层 brand 实底会变成
   「橙底上贴一张图」。贴纸文字降级时用正文色(不能继承 brand.on,那是白字)。 */
.message-bubble__body--sticker,
.message-bubble--self .message-bubble__body--sticker,
.message-bubble__body--media,
.message-bubble--self .message-bubble__body--media {
  padding: 0;
  background: none;
  color: var(--color-text-primary);
}
.message-bubble__sticker {
  width: 132px;
  height: 132px;
  border-radius: var(--radius-sm);
  object-fit: contain;
}
/* 搜索定位命中:用外扩阴影做淡底,不改变布局(避免滚动位置跳动) */
.message-bubble--hit {
  border-radius: var(--radius-md);
  background-color: color-mix(in srgb, var(--color-brand-default) 12%, transparent);
  box-shadow: 0 0 0 var(--space-8) color-mix(in srgb, var(--color-brand-default) 12%, transparent);
  transition: background-color var(--ember-duration-standard) var(--ember-ease-standard);
}
.message-bubble__text {
  white-space: pre-wrap;
}
/* 转圈:12(比按钮上的 16 小一档),取 currentColor —— 自己那侧继承 brand.on、对方是正文色 */
.message-bubble__spinner {
  flex: none;
  width: var(--ember-bubble-spinner-size);
  height: var(--ember-bubble-spinner-size);
  border: var(--ember-spinner-width) solid currentColor;
  border-top-color: transparent;
  border-radius: var(--radius-pill);
  opacity: 0.7;
  animation: message-bubble-spin var(--ember-spin-cycle) var(--ember-ease-effects) infinite;
}
@keyframes message-bubble-spin {
  to {
    transform: rotate(360deg);
  }
}
/* 失败:感叹号 + 「重发」。感叹号取 status.danger,在 brand 实底气泡上也立得住 */
.message-bubble__failed {
  display: inline-flex;
  flex: none;
  color: var(--color-status-danger);
}
.message-bubble__retry {
  flex: none;
  border: 1px solid currentColor;
  border-radius: var(--radius-pill);
  padding-block: 0;
  padding-inline: var(--space-8);
  background: none;
  color: inherit;
  font-family: var(--font-family-body);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  cursor: pointer;
}
/* 「本地文件已失效」的说明:占「重发」的同一位置,但只说明原因、不可点 */
.message-bubble__gone {
  flex: none;
  max-width: 180px;
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  opacity: 0.85;
  text-align: right;
}
/* 气泡右侧的 ⋯:只有悬停/聚焦时才露出,平时不干扰阅读。热区 44(§8.4),垂直负外边距抵消行高 */
.message-bubble__more {
  flex: none;
  align-self: center;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  margin-block: calc(var(--space-8) * -1);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-text-tertiary);
  opacity: 0;
  cursor: pointer;
  transition: opacity var(--ember-duration-fast) var(--ember-ease-fast);
}
/* 自己的消息是 row-reverse:负 order 把 ⋯ 翻回气泡右侧(最右) */
.message-bubble--self .message-bubble__more {
  order: -1;
}
.message-bubble:hover .message-bubble__more,
.message-bubble__more:focus-visible {
  opacity: 1;
}
.message-bubble__more:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 发送中:在气泡内,弱化处理(不抢内容的视线) */
.message-bubble__pending {
  flex: none;
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  opacity: 0.8;
}
/* 已读:气泡外的独立一条(自己气泡左侧),micro + text.tertiary;
   不再继承气泡里的 brand.on。不加 order —— 普通 order 在 row-reverse 下才落在左侧。 */
.message-bubble__read {
  flex: none;
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  color: var(--color-text-tertiary);
  white-space: nowrap;
}
/* 系统灰条 / 撤回提示:居中、弱化,不抢视线 */
.message-bubble--notice {
  align-self: center;
  max-width: var(--ember-bubble-max-ratio);
  margin: 0;
  padding: var(--space-4) var(--space-12);
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-sunken);
  color: var(--color-text-secondary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  text-align: center;
}
@media (prefers-reduced-motion: reduce) {
  .message-bubble--hit {
    transition: none;
  }
  .message-bubble__spinner {
    animation: none;
  }
}
</style>
