/// <reference types="vite/client" />

/** 本项目用到的环境变量(见 .env.development / .env.production / .env.test)。 */
interface ImportMetaEnv {
  readonly VITE_API_BASE?: string
  /** 演示模式账号(issue #939):两个都非空才启用,只在 `.env.production` 里配置。 */
  readonly VITE_DEMO_PHONE?: string
  readonly VITE_DEMO_PIN?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}

/** 构建期注入的应用版本(来源:web/package.json)。 */
declare const __APP_VERSION__: string
