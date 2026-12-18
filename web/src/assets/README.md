# `web/src/assets/` —— 网页端静态图片资源

## `brand-mark.png`

侧栏品牌行的 App 图标(2026-12-18 起,`AppSidebar.vue` 的 `.app-sidebar__brand-icon`)。

- **来源**:2026-12-17 主人给的 App 图标源图(1254×1254,米白底 `#FAF7F4`;同一张源图当天由
  `tools/gen_app_icons.py` 生成 Android / iOS / macOS / Windows / Flutter Web 的全套 App 图标)。
  源图本身不入库(`.local/app_icon_source.png`,已在 `.gitignore` 内)。
- **形态**:**只取图形、透明底** —— 两个对话气泡 + 中间星形镂空,保留原图形的蓝 / 青渐变与比例;
  侧栏里宽度取 `--size-icon-24`,和产品名 `APP_NAME` 并排。深色模式下直接透出卡片底色(不做反色)。
- **规格**:256×256 RGBA,居中、四周留白一致。
- **做法**(需要重生成时按这个顺序):源图裁到图形包围盒 → alpha = 与底色 `(250,247,244)` 的
  最大通道差 / 100(反预乘还原边缘颜色,避免米白边)→ 居中成正方形 → 预乘 alpha 后
  LANCZOS 缩到 256×256。同目录不要放别的品牌图,这张就是侧栏唯一那份。

## 浏览器标签页图标(`web/public/favicon.*`)

2026-12-18 补:此前 `web/index.html` 没有 `<link rel="icon">`、`web/public/` 也没有 favicon,
PC 浏览器标签页只能显示默认地球图标。**当天主人要求 favicon 不要白底**,所以是透明底(与侧栏同一份图形,
不垫米白底,标签栏底色直接透出来)。

- **来源**:同 `brand-mark.png` 的**透明底**图形(只做 LANCZOS 缩放,不合成 `#FAF7F4` 底)。
  **只从已入库的 `brand-mark.png` 生成**,不再依赖 gitignored 的 `.local/app_icon_source.png`。
- **产物**:`web/public/favicon.png`(64×64)与 `web/public/favicon.ico`(16/32/48/64 多尺寸);
  `web/index.html` 的 `<head>` 用 `<link rel="icon">` 声明,Vite 会把 `public/` 原样拷到 `dist/` 根。
- **重生成**:`brand-mark.png` 直接缩到 64×64 PNG + 多尺寸 ICO(保留 alpha,不要垫底)。
  `web/tests/unit/favicon.spec.ts` 守着 link 与文件存在 / PNG 尺寸 / 四角透明。
