import type { Plugin } from 'vue'
import PrimeVue from 'primevue/config'
import { emberPassThrough } from '@/styles/primevue-pass-through'

/**
 * 组件测试里的 PrimeVue 插件(**无样式模式 + 生产同一份 pt 映射**)。
 *
 * 为什么必须装:`primevue/inputtext` / `primevue/checkbox` 在渲染期会读
 * `$primevue.config.inputStyle`,**不装插件是 TypeError(白屏),不是「降级成无样式」**
 * —— 2026-11-30 W-5.1 实测。装上之后组件测试与生产走同一条 pass-through 路径,
 * 断言里的类名与属性才有意义。
 *
 * 用法:`mount(Comp, { global: { plugins: [pinia, primevuePlugin] } })`。
 */
export const primevuePlugin: [Plugin, Record<string, unknown>] = [
  PrimeVue,
  { unstyled: true, pt: emberPassThrough },
]
