/**
 * 版本号比较(关于页「检查更新」用)。
 *
 * 只比主 / 次 / 修订三段:``app/pubspec.yaml`` 的 ``1.0.15+16`` 去掉 ``+16`` 之后是
 * ``1.0.15``,而服务端 ``latest_version`` 也是同样形态;预发布后缀(``-beta.1``)不参与
 * 比较 —— 本项目的版本号从来不带它,写进来只会让判定规则多一条没人验证的分支。
 *
 * 抽成纯函数而不是写在页面的 ``if`` 里,是为了让「什么算新版本」有一个可测的口径:
 * 页面里那种比较一旦写错(比如按字符串比,``1.0.9`` > ``1.0.15``),人是看不出来的。
 */

/**
 * 把 ``1.0.15+16`` / ``1.0.15`` 拆成 ``[1, 0, 15]``。
 *
 * Args:
 *   version: 版本号字符串,允许带 ``+build``。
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
 * ``latest`` 是否比 ``current`` 新。
 *
 * Args:
 *   latest: 服务端给的最新版本。
 *   current: 当前这一端正在跑的版本。
 *
 * Returns:
 *   `True` 表示有新版本。
 *
 * 使用示例:
 *   ``isNewerVersion('1.0.16', '1.0.15+16')`` → `True`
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
