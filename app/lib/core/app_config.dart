import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'api_client.dart';

/// 测试里默认关闭启动版本检查(避免每个用例都多一次 /app/config 请求)。
final appConfigCheckEnabledProvider = Provider<bool>((ref) => true);

/// GET /app/config 的响应。
class AppConfig {
  const AppConfig({
    required this.minAppVersion,
    required this.latestVersion,
    required this.downloadUrl,
  });

  factory AppConfig.fromJson(Map<String, dynamic> json) => AppConfig(
        minAppVersion: (json['min_app_version'] ?? '0.0.0') as String,
        latestVersion: (json['latest_version'] ?? '0.0.0') as String,
        downloadUrl: (json['download_url'] ?? '') as String,
      );

  final String minAppVersion;
  final String latestVersion;
  final String downloadUrl;
}

/// 拉取版本配置;网络失败返回 null(启动不被阻断)。
Future<AppConfig?> fetchAppConfig(ApiClient api) async {
  try {
    final data = await api.get('/app/config') as Map<String, dynamic>;
    return AppConfig.fromJson(data);
  } catch (_) {
    return null;
  }
}

/// 把 `1.0.15+16` / `1.0.15` 拆成 `[1, 0, 15]`。
///
/// 参数说明:
/// - `version`:版本号字符串,允许带 `+build`(pubspec 的 `version:` 就是这种形态)。
///
/// 返回参数:
/// 固定三段数字;缺的段补 0,解析不出来的段按 0 处理(不抛异常)。
///
/// 备注信息:
/// 只取前三段 —— 预发布后缀(`-beta.1`)不参与比较:本项目版本号从来不带它,
/// 多一条没人验证的分支只会让判定规则更难守住。
List<int> versionParts(String version) {
  final parts = version
      .split('+')
      .first
      .split('.')
      .take(3)
      .map((part) {
        final match = RegExp(r'^\d+').firstMatch(part.trim());
        return match == null ? 0 : int.parse(match.group(0)!);
      })
      .toList();
  while (parts.length < 3) {
    parts.add(0);
  }
  return parts;
}

/// [latest] 是否比 [current] 新(分段数字比较)。
///
/// 参数说明:
/// - `latest`:服务端 / 目标版本,例如 `1.0.15`。
/// - `current`:当前这一端正在跑的版本,例如 `1.0.9`。
///
/// 返回参数:
/// `true` 表示有新版本。
///
/// 备注信息:
/// **必须逐段比数字,不能比字符串**:字符串里 `'1.0.9' > '1.0.15'`,人眼看不出来,
/// 却是「检查更新永远说已是最新」的根因。Web 侧
/// `web/src/features/settings/version.ts::isNewerVersion` 是同一口径。
///
/// 使用示例:
/// ```dart
/// isNewerVersion('1.0.15', '1.0.9');  // true
/// isNewerVersion('1.0.15', '1.0.15'); // false
/// ```
bool isNewerVersion(String latest, String current) {
  final a = versionParts(latest);
  final b = versionParts(current);
  for (var i = 0; i < 3; i++) {
    if (a[i] != b[i]) return a[i] > b[i];
  }
  return false;
}

/// 当前版本是否低于最低要求(启动护栏)。
///
/// 参数说明:
/// - `current`:当前 App 版本。
/// - `min`:服务端 `min_app_version`。
///
/// 返回参数:
/// `true` 表示必须更新后才能继续使用。
///
/// 备注信息:
/// 与关于页「检查更新」共用 [isNewerVersion] 这一个口径,不另写一份比较。
bool isOutdated({required String current, required String min}) =>
    isNewerVersion(min, current);
