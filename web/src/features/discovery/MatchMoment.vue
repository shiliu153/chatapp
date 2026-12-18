<script setup lang="ts">
import { computed, ref } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import { PhHeart } from '@phosphor-icons/vue'
import type { Candidate, Tag } from '@/api/types'
import { matchIcebreaker } from './icebreaker'
import { prefersReducedMotion } from './swipe'

/**
 * 配对情感时刻(「余烬 Ember」§7.2 第 3 条「情感时刻」/ §9.2「配对成功是独立状态」,
 * W-5.2 page spec §6 的 W-5.2b 单)。业务语义与迁移前**一行未改**:`sharedTags` → 破冰文案、
 * `myCity` → 同城文案、`close` / `chat` 两个出口,props / emits 与三个调用方
 * (`DiscoveryPage` / `LikesPage` / `VisitsPage`)保持原样。
 *
 * 换掉的是形态与动效:
 * 1. **形态**:`primevue/dialog` + `.ember-dialog-panel`(W-5.1 起的既有口径,与协议闸门、
 *    筛选面板同一组类)—— 真焦点陷阱、真 `aria-modal`、Esc 关闭;`:closable=false`(不画叉,
 *    「继续滑」就是出口)。
 * 2. **动效编排**(§7.2 第 3 条,总时长 ≈ 960ms,落在规范给的 900–1400ms 内):
 *    `emberGlow` 径向光晕从双头像位置扩散 → 双 `EmberAvatar` 96 相向碰撞(位移用
 *    `spring.gentle` 的 320ms 等价档)→ 碰撞环 + 一次性粒子飘散 → 文案与按钮淡入
 *    (`spring.effects` 的 120ms 等价档)。时间轴与缓动**全部引用** `--ember-duration-*` /
 *    `--ember-ease-*`,页面里不写第二条曲线、不写死时长(§7.4)。
 * 3. **减弱动态效果**:`prefers-reduced-motion: reduce` 时**直接呈现完成帧** —— 不加
 *    `--animate` 类,因此不渲染粒子、不跑任何位移/缩放(§7.3)。
 * 4. **可跳过**:点面板任意处、点遮罩、按 Esc 都发 `close`(§7.2「全程可点击跳过」/§7.3
 *    「超过 400ms 的动画必须可跳过」);「去聊天」与「继续滑」在 `@click.stop` 容器里,
 *    不会顺带触发「跳过」。
 *
 * 无障碍(§8.4):配对成功是**结果**,不是动画 —— 标题 `text-title` 24 Fraunces 与双方头像
 * 一开始就在 DOM 里可读,动画只是加分项;标题挂 `${id}_header`,PrimeVue 用它拼
 * `aria-labelledby`(缺了 axe 判 critical,W-5.1 已踩过)。
 */
const props = withDefaults(
  defineProps<{
    candidate: Candidate
    /** 配对那一刻的共同标签(滑卡响应直接带回) */
    sharedTags?: Tag[]
    /** 我的城市:与对方同城才会展示「你们都在 X」 */
    myCity?: string
  }>(),
  { sharedTags: () => [], myCity: '' },
)
const emit = defineEmits<{ close: []; chat: [] }>()

/** 共同点只在「配对那一刻」说一句:有共同标签说标签,否则只在同城时说城市。 */
const icebreaker = computed(() =>
  matchIcebreaker({
    sharedTagNames: props.sharedTags.map((tag) => tag.name),
    myCity: props.myCity,
    peerCity: props.candidate.city,
  }),
)

const MOMENT_ID = 'match-moment'

/** 面板由父级 `v-if` 挂载,所以这里恒为打开;关闭只走 `close` 事件(父级负责卸载)。 */
const open = ref(true)

/**
 * PrimeVue 的 part 只带类名、`style: {}`(让全局 pt 的内联常态值退位,交给
 * `ember-components.css`;理由见该文件头部)。遮罩**不传** `style`,否则会把全局 pt 给的
 * `overlay.scrim` 底色顶掉。
 */
const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
}

/**
 * 是否播放编排。**只为假时不播**,判断口径复用滑卡那一份 `prefersReducedMotion()`
 * (§7.3 / §8.4,与 `ember-components.css` 的媒体查询同一口径)。
 *
 * 只在挂载时读一次:系统偏好在会话中途切换属于极边缘场景,那条路径由样式表里的
 * `@media (prefers-reduced-motion: reduce)` 块兜住(它会把正在跑的动画直接掐掉)。
 */
const animate = !prefersReducedMotion()

/** 对方头像:与卡面同一取法(`photos[0]`,只含已过审)。 */
const peerPhoto = computed(() => props.candidate.photos[0]?.url ?? null)

/**
 * 粒子参数(§7.2「粒子飘散」,**一次性**,§7.3 禁止纯装饰的循环动画)。
 * 固定取值而不是真随机:轨迹每次一致,手测与截图能对上;角度均分 360°、起点错开 18°。
 * 颜色只取 `brand.default`(§2「单一强调色」),不像 App 自绘那样铺四色。
 */
const particles = Array.from({ length: 10 }, (_, i) => {
  const angle = 18 + i * 36
  const distance = 56 + ((i * 29) % 48)
  const size = 3 + (i % 3)
  return {
    key: angle,
    style: `--mm-particle-angle: ${angle}deg; --mm-particle-distance: ${distance}px; --mm-particle-size: ${size}px`,
  }
})

/** Esc / 点遮罩 / 点面板任意处都汇到这一处:只发 close。 */
function onVisibleChange(visible: boolean): void {
  if (!visible) emit('close')
}

/** 点任意处跳过编排(§7.2)。 */
function onSkip(): void {
  emit('close')
}
</script>

<template>
  <Dialog
    :id="MOMENT_ID"
    v-model:visible="open"
    :pt="pt"
    :modal="true"
    :show-header="false"
    :closable="false"
    :draggable="false"
    :close-on-escape="true"
    :dismissable-mask="true"
    append-to="self"
    unstyled
    @update:visible="onVisibleChange"
  >
    <div
      class="match-moment"
      :class="{ 'match-moment--animate': animate }"
      @click="onSkip"
    >
      <!-- 舞台:装饰层全部 aria-hidden;头像本身保留语义(配对是结果,不是动画) -->
      <div class="match-moment__stage">
        <span class="match-moment__glow" aria-hidden="true" />
        <template v-if="animate">
          <span class="match-moment__burst" aria-hidden="true" />
          <span class="match-moment__particles" aria-hidden="true">
            <span
              v-for="p in particles"
              :key="p.key"
              class="match-moment__particle"
              :style="p.style"
            />
          </span>
        </template>
        <span class="match-moment__avatar match-moment__avatar--mine">
          <EmberAvatar name="我" :size="96" glow />
        </span>
        <span class="match-moment__avatar match-moment__avatar--peer">
          <EmberAvatar
            :src="peerPhoto"
            :name="props.candidate.nickname"
            :size="96"
            glow
          />
        </span>
        <span class="match-moment__heart" aria-hidden="true">
          <PhHeart :size="30" weight="fill" aria-hidden="true" />
        </span>
      </div>

      <div class="match-moment__body">
        <!-- PrimeVue 用 `${id}_header` 拼 aria-labelledby,这个 id 必须真实存在(否则 axe 判 critical) -->
        <h2 :id="`${MOMENT_ID}_header`" class="match-moment__title">你们互相喜欢</h2>
        <p class="match-moment__desc">和 {{ props.candidate.nickname || '对方' }} 打个招呼吧</p>
        <p v-if="icebreaker" class="match-moment__icebreaker">{{ icebreaker }}</p>
      </div>

      <!-- 两个出口自己处理点击,不冒泡到「点任意处跳过」 -->
      <div class="match-moment__actions" @click.stop>
        <EmberButton
          class="match-moment__chat"
          variant="primary"
          size="lg"
          block
          @click="emit('chat')"
        >
          去聊天
        </EmberButton>
        <EmberButton
          class="match-moment__close"
          variant="text"
          block
          @click="emit('close')"
        >
          继续滑
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
/* ============================================================
   配对情感时刻(Ember §7.2 第 3 条 / W-5.2 page spec §6)
   ------------------------------------------------------------
   1. 底色与铺满视口由 Dialog 负责:遮罩拿到全局 pt 的 `overlay.scrim` 与 fixed 居中,
      面板拿到 `.ember-dialog-panel`(480 / radius.lg / 内边距 24 / 深色描边)。
      本文件**不重定义**这两处取值。
   2. 时间轴只引用 `--ember-duration-*` / `--ember-ease-*`(spec §7.4 的四档等价替身),
      页面里不出现第二条曲线、不写死时长。
   3. 基底样式 = **完成帧**(头像已碰撞、光晕已铺开、文案可见);`.match-moment--animate`
      再叠加编排。减弱动态效果时不加这个类,于是天然停在完成帧(spec §7.3)。
   ============================================================ */
.match-moment {
  /* 编排几何(与 App E-5.2 `MatchOverlay` 同口径):碰撞后双头像圆心距 66、入场位移 56、
     舞台 280、爆发环 120 → 260。这些是**编排几何**而不是间距档位,`design/tokens` 里
     没有对应值(§10.4 过渡期:Web 专属派生没有对应物),所以落成页面本地变量。 */
  --mm-avatar-gap: 66px;
  --mm-avatar-travel: 56px;
  --mm-stage-size: 280px;
  --mm-glow-from: 0.46; /* 130 / 280 */
  --mm-burst-from: 0.43; /* 120 / 280 */
  --mm-burst-to: 0.93; /* 260 / 280 */
  --mm-burst-width: 2px;

  /* 相位时间轴:总时长 ≈ 960ms(规范给的区间是 900–1400ms) */
  --mm-glow-duration: calc(var(--ember-duration-gentle) * 3); /* 960ms:光晕铺满全程 */
  --mm-burst-delay: var(--ember-duration-gentle); /* 320ms:碰撞完成那一刻 */
  --mm-text-delay: calc(var(--ember-duration-gentle) * 2); /* 640ms:碰撞 + 爆发展开之后 */

  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-16);
  text-align: center;
}

/* ---------- 舞台与装饰层 ---------- */
.match-moment__stage {
  position: relative;
  width: var(--mm-stage-size);
  height: var(--mm-stage-size);
  margin-inline: auto;
}
/* `emberGlow`:朱砂 @12% 自中心向外淡出(spec §18.6:不是高饱和双色渐变) */
.match-moment__glow {
  position: absolute;
  inset: 0;
  border-radius: var(--radius-pill);
  background: radial-gradient(
    circle,
    color-mix(in srgb, var(--color-brand-default) 12%, transparent) 55%,
    color-mix(in srgb, var(--color-brand-default) 0%, transparent) 100%
  );
}
/* 碰撞爆发环:一圈朱砂描边向外散开,一次性 */
.match-moment__burst {
  position: absolute;
  inset: 0;
  border: var(--mm-burst-width) solid color-mix(in srgb, var(--color-brand-default) 65%, transparent);
  border-radius: var(--radius-pill);
  opacity: 0;
}
.match-moment__particles {
  position: absolute;
  inset: 0;
}
.match-moment__particle {
  position: absolute;
  top: 50%;
  left: 50%;
  width: var(--mm-particle-size);
  height: var(--mm-particle-size);
  border-radius: var(--radius-pill);
  background-color: color-mix(in srgb, var(--color-brand-default) 85%, transparent);
  opacity: 0;
}

/* ---------- 双头像(96)+ 心形 ---------- */
.match-moment__avatar {
  position: absolute;
  top: 50%;
  left: 50%;
  display: flex;
}
/* 完成帧:双方各让开 `--mm-avatar-gap` 的一半,圆心距 66 */
.match-moment__avatar--mine {
  transform: translate(-50%, -50%) translateX(calc(var(--mm-avatar-gap) / -2));
}
.match-moment__avatar--peer {
  transform: translate(-50%, -50%) translateX(calc(var(--mm-avatar-gap) / 2));
}
.match-moment__heart {
  position: absolute;
  top: 50%;
  left: 50%;
  display: flex;
  color: var(--color-brand-default);
  transform: translate(-50%, -50%);
}

/* ---------- 文案与出口 ---------- */
.match-moment__body {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
}
.match-moment__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display); /* Fraunces,title 档 */
  font-size: var(--font-size-title); /* 24 */
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.match-moment__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.match-moment__icebreaker {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-sunken);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.match-moment__actions {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  width: 100%;
}

/* ============================================================
   编排:位移用 spatial 档(gentle),纯透明度用 effects 档(spec §7.1 选档规则)
   ============================================================ */
.match-moment--animate .match-moment__glow {
  animation: match-moment-glow var(--mm-glow-duration) var(--ember-ease-gentle) both;
}
.match-moment--animate .match-moment__burst {
  animation: match-moment-burst var(--ember-duration-gentle) var(--ember-ease-standard)
    var(--mm-burst-delay) both;
}
.match-moment--animate .match-moment__particle {
  animation: match-moment-particle var(--ember-duration-gentle) var(--ember-ease-gentle)
    var(--mm-burst-delay) both;
}
.match-moment--animate .match-moment__avatar--mine {
  animation: match-moment-collide-right var(--ember-duration-gentle) var(--ember-ease-gentle) both;
}
.match-moment--animate .match-moment__avatar--peer {
  animation: match-moment-collide-left var(--ember-duration-gentle) var(--ember-ease-gentle) both;
}
.match-moment--animate .match-moment__heart {
  animation: match-moment-heart var(--ember-duration-fast) var(--ember-ease-fast)
    var(--mm-burst-delay) both;
}
.match-moment--animate .match-moment__body,
.match-moment--animate .match-moment__actions {
  animation: match-moment-fade-in var(--ember-duration-effects) var(--ember-ease-effects)
    var(--mm-text-delay) both;
}

@keyframes match-moment-glow {
  from {
    opacity: 0;
    transform: scale(var(--mm-glow-from));
  }
  to {
    opacity: 1;
    transform: scale(1);
  }
}
/* `animation-fill-mode: both` 会让元素在**延迟期间**就取 `from` 的取值,而爆发环与粒子的
   延迟正好是碰撞那 320ms —— 所以这两条关键帧必须从「透明」起步,否则头像还没撞上就先闪
   一圈环、中心先凝出一坨粒子。 */
@keyframes match-moment-burst {
  0% {
    opacity: 0;
    transform: scale(var(--mm-burst-from));
  }
  15% {
    opacity: 0.65;
  }
  100% {
    opacity: 0;
    transform: scale(var(--mm-burst-to));
  }
}
@keyframes match-moment-particle {
  0% {
    opacity: 0;
    transform: translate(-50%, -50%) rotate(var(--mm-particle-angle)) translateX(0);
  }
  20% {
    opacity: 0.85;
  }
  100% {
    opacity: 0;
    transform: translate(-50%, -50%) rotate(var(--mm-particle-angle))
      translateX(var(--mm-particle-distance));
  }
}
/* 「我的」在左:从更外侧滑到碰撞位;「对方」镜像 */
@keyframes match-moment-collide-right {
  from {
    transform: translate(-50%, -50%)
      translateX(calc(var(--mm-avatar-gap) / -2 - var(--mm-avatar-travel)));
  }
  to {
    transform: translate(-50%, -50%) translateX(calc(var(--mm-avatar-gap) / -2));
  }
}
@keyframes match-moment-collide-left {
  from {
    transform: translate(-50%, -50%)
      translateX(calc(var(--mm-avatar-gap) / 2 + var(--mm-avatar-travel)));
  }
  to {
    transform: translate(-50%, -50%) translateX(calc(var(--mm-avatar-gap) / 2));
  }
}
@keyframes match-moment-heart {
  from {
    opacity: 0;
    transform: translate(-50%, -50%) scale(0.6);
  }
  to {
    opacity: 1;
    transform: translate(-50%, -50%) scale(1);
  }
}
@keyframes match-moment-fade-in {
  from {
    opacity: 0;
    transform: translateY(var(--space-8));
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/* 减弱动态效果(spec §7.3):位移与缩放全部取消,元素直接停在完成帧。
   选择器与上面的动画规则同特异性,靠块顺序覆盖 —— 这不只服务「挂载时就减弱」那条路径
   (那条在 JS 侧根本不会加 `--animate`),也兜住「编排途中系统切成减弱」。 */
@media (prefers-reduced-motion: reduce) {
  .match-moment--animate .match-moment__glow,
  .match-moment--animate .match-moment__burst,
  .match-moment--animate .match-moment__particle,
  .match-moment--animate .match-moment__avatar--mine,
  .match-moment--animate .match-moment__avatar--peer,
  .match-moment--animate .match-moment__heart,
  .match-moment--animate .match-moment__body,
  .match-moment--animate .match-moment__actions {
    animation: none;
  }
}
</style>
