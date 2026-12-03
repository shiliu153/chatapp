<script setup lang="ts">
import { ref } from 'vue'
import EmberActionButton from '@/components/ember/EmberActionButton.vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberBadge from '@/components/ember/EmberBadge.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberCheckbox from '@/components/ember/EmberCheckbox.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
import EmberSwitch from '@/components/ember/EmberSwitch.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import EmberToast from '@/components/ember/EmberToast.vue'
import IconHeart from '@/components/icons/IconHeart.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import IconMagnifyingGlass from '@/components/icons/IconMagnifyingGlass.vue'
import IconX from '@/components/icons/IconX.vue'
import { useToast } from '@/composables/useToast'

/**
 * 组件目检页(开发期可达,**不进用户路径**)。
 *
 * W-5.6b 的职责只有「对齐」:把 `components/ember/` + `components/icons/` 已有的
 * 组件与 `ember-components.css` 的几个容器类都摆出来,配状态矩阵(默认 / 选中 /
 * 禁用 / 加载 / 错误),**不新增任何视觉取值** —— 这里出现的每个值都来自 token 或
 * 组件自身,页面自己只负责排布。
 *
 * 交互态(hover / focus-visible / pressed)靠真实鼠标与键盘:静态页面画不出来,
 * 所以每节下面留一句「怎么看」,而不是用假类名硬摆一个像 hover 的样子。
 */

const text = ref('')
const phone = ref('13800000001')
const note = ref('')
const checked = ref(true)
const switched = ref(true)
const reason = ref('')
const tab = ref<'recommend' | 'following'>('recommend')
const toast = useToast()

const TABS = [
  { value: 'recommend', label: '推荐' },
  { value: 'following', label: '关注' },
] as const
/** 单选示例(值域就是真实的 `ReportType`,目检页不另造一套) */
const REASONS: { value: string; label: string }[] = [
  { value: 'harassment', label: '骚扰' },
  { value: 'porn', label: '色情' },
]

/** 空态插画:与回声页同一张(目检页不需要自己的导出物) */
const ART = {
  light: '/illustrations/square_empty_light.png',
  dark: '/illustrations/square_empty_dark.png',
}
</script>

<template>
  <main class="dev">
    <h1 class="dev__h1">余烬 Ember 组件目检</h1>
    <p class="dev__legend">
      状态矩阵:默认 / 选中 / 禁用 / 加载 / 错误。hover、focus-visible 与 pressed 需要用鼠标与
      Tab 键真实操作;深色模式从设置页切换后对照一遍(描边代替阴影)。
    </p>

    <section class="dev__group">
      <h2 class="dev__h2">按钮 EmberButton</h2>
      <div class="dev__row">
        <EmberButton>主要</EmberButton>
        <EmberButton variant="secondary">次要</EmberButton>
        <EmberButton variant="text">文字</EmberButton>
        <EmberButton variant="danger">危险</EmberButton>
      </div>
      <div class="dev__row">
        <EmberButton loading>加载中</EmberButton>
        <EmberButton disabled>禁用</EmberButton>
        <EmberButton size="lg">大号 52</EmberButton>
      </div>
      <EmberButton block size="lg">通栏大按钮</EmberButton>
    </section>

    <section class="dev__group">
      <h2 class="dev__h2">输入 EmberField / EmberTextarea / EmberCheckbox / EmberRadioChip</h2>
      <EmberField v-model="text" label="昵称" placeholder="说点什么" />
      <EmberField v-model="phone" label="手机号" error="验证码错误,请重试" />
      <EmberField
        :model-value="''"
        label="禁用态"
        disabled
        placeholder="不可编辑"
      />
      <EmberTextarea
        v-model="note"
        label="补充说明"
        placeholder="最多 200 字"
        :maxlength="200"
      />
      <EmberCheckbox v-model="checked" label="接收消息通知" />
      <EmberCheckbox :model-value="false" label="禁用 / 未选" disabled />
      <EmberCheckbox :model-value="false" label="错误态" error="必须同意才能继续" />
      <EmberRadioChip
        v-model="reason"
        name="dev-reason"
        label="单选示例"
        :options="REASONS"
      />
    </section>

    <section class="dev__group">
      <h2 class="dev__h2">选择与切换 EmberChip / EmberSegmented / EmberSwitch</h2>
      <div class="dev__row">
        <EmberChip>未选</EmberChip>
        <EmberChip selected>已选</EmberChip>
        <EmberChip disabled>禁用</EmberChip>
        <EmberChip as="span" size="sm">静态小号</EmberChip>
      </div>
      <EmberSegmented v-model="tab" label="示例分段" :options="TABS" />
      <EmberSwitch v-model="switched" label="隐身浏览" />
      <EmberSwitch :model-value="false" label="禁用开关" disabled />
    </section>

    <section class="dev__group">
      <h2 class="dev__h2">头像 / 角标 / 动作钮</h2>
      <div class="dev__row">
        <EmberAvatar name="小雨" :size="96" />
        <EmberAvatar name="小雨" :size="56" online />
        <EmberAvatar name="A" :size="40" glow />
        <EmberAvatar :size="32" />
        <EmberAvatar :size="28" online />
      </div>
      <div class="dev__row">
        <EmberBadge :count="3" />
        <EmberBadge :count="120" />
        <EmberBadge :count="1" dot />
      </div>
      <div class="dev__row">
        <EmberActionButton variant="primary" :size="64" label="喜欢">
          <IconHeartFill :size="28" />
        </EmberActionButton>
        <EmberActionButton variant="neutral" :size="64" label="跳过">
          <IconX :size="28" />
        </EmberActionButton>
        <EmberActionButton variant="neutral" :size="56" label="搜索">
          <IconMagnifyingGlass :size="24" />
        </EmberActionButton>
        <EmberActionButton
          variant="primary"
          :size="56"
          label="已禁用"
          disabled
        >
          <IconHeart :size="24" />
        </EmberActionButton>
      </div>
    </section>

    <section class="dev__group">
      <h2 class="dev__h2">容器类 .ember-card / .ember-popover / .ember-bubble / .ember-skeleton</h2>
      <div class="dev__row">
        <div class="ember-card dev__sample">.ember-card(surface.card + radius.lg + elev.1)</div>
        <div class="ember-popover dev__sample">
          <button type="button" class="ember-popover__item">普通操作</button>
          <button type="button" class="ember-popover__item ember-popover__item--danger">
            危险操作
          </button>
        </div>
      </div>
      <div class="dev__row">
        <p class="ember-bubble ember-bubble--peer">对方的气泡</p>
        <p class="ember-bubble ember-bubble--self">自己的气泡</p>
      </div>
      <div class="dev__skeletons" aria-hidden="true">
        <div class="dev__skeleton ember-skeleton" />
        <div class="dev__skeleton dev__skeleton--short ember-skeleton" />
      </div>
    </section>

    <section class="dev__group">
      <h2 class="dev__h2">表单卡 EmberFormCard / 空态 EmberEmpty / Toast</h2>
      <EmberFormCard title="卡片标题" description="说明一行">
        <EmberButton block>卡内主按钮</EmberButton>
      </EmberFormCard>
      <EmberFormCard title="失败态" error="服务器开小差了">
        <EmberField v-model="text" label="已填内容保留" />
      </EmberFormCard>
      <EmberEmpty :illustration="ART" title="还没有内容" description="空态 = 插画 + 标题 + 说明" />
      <EmberButton class="dev__toast-trigger" variant="secondary" @click="toast.show('已复制')">
        弹一条 Toast
      </EmberButton>
      <EmberToast :text="toast.text.value" />
    </section>
  </main>
</template>

<style scoped>
.dev {
  display: flex;
  flex-direction: column;
  gap: var(--space-24);
  max-width: 900px;
  margin: 0 auto;
  padding: var(--space-24) var(--space-20);
}
.dev__h1 {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.dev__legend {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.dev__group {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  padding-top: var(--space-16);
  border-top: 1px solid var(--color-border-divider);
}
.dev__h2 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.dev__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-12);
}
.dev__sample {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.dev__skeletons {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
}
.dev__skeleton {
  height: 20px;
}
.dev__skeleton--short {
  width: 60%;
}
.dev__toast-trigger {
  align-self: flex-start;
}
</style>
