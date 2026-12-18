# Web 图标约定(2026-12-18 起)

唯一来源:**`@phosphor-icons/vue`** 官方包(Phosphor Icons,MIT)。旧的手抄
`web/src/components/icons/` 目录(43 个 `.vue` + README)已随本次迁移整目录删除。

## 怎么用

```vue
<script setup lang="ts">
import { PhHeart } from '@phosphor-icons/vue'
</script>

<template>
  <PhHeart :size="20" aria-hidden="true" />
</template>
```

- **尺寸**:显式传 `:size`,只用规范 §6 的三档 `16` / `20` / `24`。不传时库默认 `1em`,会跟着字号跑。
- **字重**:普通态 Regular(默认);选中 / 已激活态用 `weight="fill"`(同一枚组件,不再有 `*Fill.vue`)。
  `EmberNavItem` 已按 `active` 自动切 `regular` / `fill`。
- **可访问名**:图标一律是装饰,模板里统一 `aria-hidden="true"`;语义由外层按钮 / 链接的
  `aria-label` 或行内文字承担(§8.4)。
- **颜色**:库默认 `fill="currentColor"`,颜色由外层 `color` / CSS 取语义 token,不在标签上写死色值。
- **不要**:在页面里写 emoji 当图标、或手绘内联 `<svg>`。`UndoButton` 的倒计时环是进度条几何,不是图标。

## 为什么换

- Ember 规范 §6 本来就写「Web:`@phosphor-icons/vue`」;W-5.0 当时为了零新依赖手抄了 43 个
  SVG 组件,换包后形状跟上游一致,但每次补图标都要抄 path、抄错没人发现。
- 包走 ESM + `sideEffects: false`,Vite 构建按 import tree-shake,不会把 1500 枚图标全打进产物。
- 形状以 `@phosphor-icons/vue` 2.x 为准(比手抄时用的 v1 path 略有更新,属预期)。
