/**
 * 样式底座(E-3 起)。顺序即层叠顺序,自上而下:
 *
 * 1. `tokens.generated.css` —— 「余烬 Ember」生成物(`design/tokens/*.json` →
 *    `scripts/design_tokens.py`),**唯一的事实来源,禁手改**。
 * 2. `base.css` —— 全局重置、@font-face、焦点圈。
 * 3. `ember-components.css` —— 「余烬 Ember」组件层(W-5.1):动效映射(§7.4)、
 *    焦点环、`emberGlow`、Web 布局几何,以及 `components/ember/` 各组件的类。
 *    它在 base.css **之后**:reduced-motion 的 120ms 线性降级要能盖住 base.css 的
 *    `0.01ms` 全局兜底(两条都是 `!important`,靠层叠顺序定胜负)。
 * 4. `tailwind.css` —— `@theme inline` 把 token 转发成语义工具类(`bg-surface-card` 等),
 *    供 E-5 起的新页面使用;不引 preflight(见该文件头注释)。
 *
 * 过渡期兼容层 `ember-compat.css`(旧变量名 → Ember 语义 token 的映射)已在 W-5.6c
 * 随收尾删除:旧别名引用已清零,页面一律直接写 Ember 语义 token 名。
 */
import './styles/tokens.generated.css'
import './styles/base.css'
import './styles/ember-components.css'
import './styles/tailwind.css'
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import PrimeVue from 'primevue/config'
import App from './App.vue'
import { router } from './router'
import { installClientErrorReporting } from './api/clientErrors'
import ForceUpdate from './features/app/ForceUpdate.vue'
import { APP_VERSION } from './features/settings/appInfo'
import { isOutdated } from './features/app/version'
import { applyStoredTheme } from './stores/theme'
import { emberPassThrough } from './styles/primevue-pass-through'

// 外观:在 createApp 之前就把 data-theme 写上,深色用户首屏不会先闪一下白
applyStoredTheme()

interface AppConfig {
  min_app_version: string
  latest_version: string
  download_url: string
}

/** 前端未捕获异常上报(开关见 .env.* 的 VITE_ERROR_REPORTING,本地/测试默认关)。 */
const errorReporter = installClientErrorReporting({ appVersion: APP_VERSION })

async function bootstrap(): Promise<void> {
  let config: AppConfig | null = null
  try {
    const response = await fetch('/api/v1/app/config')
    if (response.ok) config = (await response.json()) as AppConfig
  } catch {
    // 网络抖动不阻断启动
  }
  if (config && isOutdated(APP_VERSION, config.min_app_version)) {
    createApp(ForceUpdate, {
      current: APP_VERSION,
      min: config.min_app_version,
      downloadUrl: config.download_url,
    }).mount('#app')
    return
  }
  const app = createApp(App)
  // 组件渲染/生命周期里的异常不会触发 window.onerror,只能靠 Vue 自己的钩子
  app.config.errorHandler = (error, _instance, info) => {
    errorReporter.report(error, { stack: error instanceof Error ? error.stack : info })
    console.error(error)
  }
  // PrimeVue 只做无样式模式:组件行为/键盘/ARIA 由它负责,视觉全部来自 pt 里的 CSS 变量
  // (`src/styles/primevue-pass-through.ts`)。这里不注册任何组件 —— E-5 逐页迁移时
  // 按需 `import Button from 'primevue/button'`,避免把整包打进产物。
  app
    .use(createPinia())
    .use(router)
    .use(PrimeVue, { unstyled: true, pt: emberPassThrough })
    .mount('#app')
}

void bootstrap()
