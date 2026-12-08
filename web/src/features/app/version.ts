/**
 * 版本号比较:启动护栏(`main.ts` 的「更新才能继续用」)与关于页「检查更新」
 * **共用同一份逐段比较实现**,只此一份。
 *
 * 只比主 / 次 / 修订三段:`app/pubspec.yaml` 的 `1.0.15+16` 去掉 `+16` 之后是
 * `1.0.15`,而服务端 `min_app_version` / `latest_version` 也是同样形态;预发布
 * 后缀(`-beta.1`)不参与比较 —— 本项目的版本号从来不带它,写进来只会让判定规则
 * 多一条没人验证的分支。
 *
 * 抽成纯函数而不是写在调用处的 `if` 里,是为了让「什么算新版本」有一个可测的口径:
 * 调用处那种比较一旦写错(比如按字符串比,`1.0.9` > `1.0.15`),人是看不出来的。
 *
 * App 侧 `app/lib/core/app_config.dart` 的 `versionParts` / `isNewerVersion` /
 * `isOutdated` 与本文件同构(2026-12-08 两端一起收成一份实现)。
 */

/**
 * 把 `1.0.15+16` / `1.0.15` 拆成 `[1, 0, 15]`。
 *
 * Args:
 *   version: 版本号字符串,允许带 `+build`。
 *
 * Returns:
 *   三段数字;缺省的段按 0 补齐,解析不出来的段当 0(不抛异常)。
 */
export function versionParts(version: string): number[] {
  const core = version.split('+')[0] ?? ''
  const parts = core.split('.').slice(0, 3).map((part) => {
    const match = /^\d+/.exec(part.trim())
    return match ? Number(match[0]) : 0
  })
  while (parts.length < 3) parts.push(0)
  return parts
}

/**
 * `latest` 是否比 `current` 新。
 *
 * Args:
 *   latest: 服务端给的最新版本。
 *   current: 当前这一端正在跑的版本。
 *
 * Returns:
 *   `True` 表示有新版本。
 *
 * 使用示例:
 *   `isNewerVersion('1.0.16', '1.0.15+16')` → `True`
 */
export function isNewerVersion(latest: string, current: string): boolean {
  const a = versionParts(latest)
  const b = versionParts(current)
  for (let i = 0; i < 3; i += 1) {
    const left = a[i] ?? 0
    const right = b[i] ?? 0
    if (left !== right) return left > right
  }
  return false
}

/**
 * 当前版本是否低于最低要求(启动护栏)。
 *
 * Args:
 *   current: 当前这一端正在跑的版本。
 *   min: 服务端 `min_app_version`。
 *
 * Returns:
 *   `True` 表示必须更新后才能继续使用。
 *
 * 备注信息:
 *   与关于页「检查更新」共用 `isNewerVersion` 这一个口径,不另写一份比较 ——
 *   「最低要求比当前版本新」就是「当前版本低于最低要求」。
 *
 * 使用示例:
 *   `isOutdated('1.0.9', '1.0.15+16')` → `True`
 */
export function isOutdated(current: string, min: string): boolean {
  return isNewerVersion(min, current)
}
