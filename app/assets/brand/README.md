# 品牌图形(`assets/brand/`)

## `brand_mark.png`

App 内品牌区(`EmberBrandMark`:启动页 / 登录页 / 关于页)使用的好巧图形。

- **来源**:逐字节复制自网页端侧栏同一份图形 `web/src/assets/brand-mark.png`
  (源图与透明底口径见 `web/src/assets/README.md`)——网页端与 App 用**同一张图**,
  避免两端口径漂移。**不要**从 gitignored 的 `.local/app_icon_source.png` 重新生成。
- **规格**:256×256 RGBA,透明底;蓝青双气泡 + 中间星形镂空,与 App 桌面图标同源。
- **用法**:`app/lib/features/auth/ember_brand_mark.dart` 的 `EmberBrandMark` 以
  `Image.asset('assets/brand/brand_mark.png', width: size, height: size, fit: BoxFit.contain)`
  静态渲染;不垫朱砂底块(暖纸色 `surfacePage` 上直接透出图标的透明底)。
