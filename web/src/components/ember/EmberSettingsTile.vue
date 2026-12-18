<script setup lang="ts">
import { computed } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import { RouterLink } from 'vue-router'
import { PhCaretRight } from '@phosphor-icons/vue'

/**
 * 设置行 / 列表入口(W-5.5a page spec §3.2 / §3.4;W-5.5b 的设置七页只消费)。
 *
 * 形态:`[图标] 标题 + 副标题? … [右侧 slot:值 / 开关] [caret-right]`。
 * 视觉全部在 `src/styles/ember-components.css` 的 `.ember-settings-tile*`(行高 68–76、
 * 按压 `surface.sunken`、disabled 文字 `text.tertiary`、箭头 18 `text.tertiary`)。
 *
 * 外壳按 props 决定,而不是让页面自己包一层链接:「整行可点」这件事必须落在真正的
 * 交互元素上,否则键盘 Tab 找不到它、读屏也念不出「能进去」(§8.4)。
 *
 * - 给了 `to` 且未 disabled → `RouterLink`(整行就是一个链接);
 * - `static` → `div`(纯展示行,控件在右侧 slot 里,见下);
 * - 否则 → `button`(页内动作,例如「管理」)。`disabled` 时用原生禁用,
 *   标题/副标题/图标/箭头一起退到三级色。
 *
 * 右侧 slot 是**默认插槽**:塞值(`.ember-settings-tile__value`)、塞 `EmberSwitch`、
 * 塞「下线」按钮都行;`chevron` 默认跟随「是不是链接」—— 开关行显式 `:chevron="false"`。
 *
 * **`static` 是 W-5.5b 补的一档**(page spec §3.4 的开关行 / 设备行 / 黑名单行):
 * 这几行真正可交互的是**右侧控件**(开关、下线、解除拉黑),外壳如果仍是 `button`,
 * 就会把一个 `input` / `button` 套进另一个 `button` —— 嵌套交互元素是非法 HTML,
 * 键盘与读屏也会拿到两个互相覆盖的「整行可点」。所以这些行的外壳退成 `div`:
 * 不进 Tab 顺序、不派发 click,语义完全由右侧控件承担,标题仍作为开关的可见文字标签
 * (`EmberSwitch` 的 `hideLabel` 就是这么用的)。
 */
const props = withDefaults(
  defineProps<{
    /** 行主文字(17/w600) */
    title: string
    /** 行副文字(13/`text.secondary`) */
    subtitle?: string
    /** 给了就是链接行(二级页入口);不给就是页内动作 */
    to?: RouteLocationRaw
    /** 纯展示行:外壳是 `div`(行内控件自带交互,见上) */
    static?: boolean
    disabled?: boolean
    /** 尾部 `caret-right` 18;默认 = 给了 `to` 才显示 */
    chevron?: boolean
  }>(),
  { subtitle: '', to: undefined, static: false, disabled: false, chevron: undefined },
)

const emit = defineEmits<{ click: [MouseEvent] }>()

/** 链接行只在「有 `to` 且未禁用」时成立;`static` 与其余情况分别落到 `div` / `button`。 */
const isLink = computed(() => Boolean(props.to) && !props.disabled)

/** 外壳元素:`RouterLink` / 纯展示 `div` / 页内动作 `button`(`static` 优先于 `to`)。 */
const tag = computed(() => {
  if (props.static) return 'div'
  return isLink.value ? RouterLink : 'button'
})

/** 箭头:显式给了就听显式;没给就跟随「是不是链接」(纯展示行不带箭头)。 */
const showChevron = computed(() => props.chevron ?? (isLink.value && !props.static))

/** 禁用行不派发业务事件(与 EmberButton 同口径)。 */
function onClick(event: MouseEvent): void {
  if (props.disabled || props.static) return
  emit('click', event)
}
</script>

<template>
  <component
    :is="tag"
    class="ember-settings-tile"
    :class="{ 'ember-settings-tile--disabled': props.disabled, 'ember-settings-tile--static': props.static }"
    :to="isLink ? props.to : undefined"
    :type="tag === 'button' ? 'button' : undefined"
    :disabled="tag === 'button' ? props.disabled : undefined"
    :aria-disabled="props.disabled ? 'true' : undefined"
    @click="onClick"
  >
    <span v-if="$slots.icon" class="ember-settings-tile__icon"><slot name="icon" /></span>
    <span class="ember-settings-tile__text">
      <span class="ember-settings-tile__title">{{ props.title }}</span>
      <span v-if="props.subtitle" class="ember-settings-tile__subtitle">{{ props.subtitle }}</span>
    </span>
    <slot />
    <span v-if="showChevron" class="ember-settings-tile__chevron">
      <PhCaretRight :size="18" aria-hidden="true" />
    </span>
  </component>
</template>
