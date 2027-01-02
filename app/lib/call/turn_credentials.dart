import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/api_client.dart';
import '../core/providers.dart';

/// 语音通话 TURN 临时凭证(`POST /api/v1/im/call/turn_credentials` 的 200 响应)。
///
/// 字段与后端契约及 Web `TurnCredentials` 对齐;缺字段/类型不对抛 [FormatException],
/// 由控制器统一转成「无法建立语音连接，请检查网络」。不在日志里打印 [credential]。
class TurnCredentials {
  const TurnCredentials({
    required this.urls,
    required this.username,
    required this.credential,
    required this.ttl,
  });

  /// 从后端 JSON 解析并校验形状。
  ///
  /// 参数说明:
  ///   json: 响应体对象;必须包含非空字符串数组 `urls`、非空字符串 `username` /
  ///     `credential`、正数 `ttl`。
  ///
  /// 返回参数:
  ///   校验通过的 [TurnCredentials]。
  ///
  /// 使用示例:
  ///   `TurnCredentials.fromJson({'urls': [...], 'username': '...', 'credential': '...', 'ttl': 7200})`
  ///
  /// 异常:
  ///   任一字段缺失或类型不对抛 [FormatException]。
  factory TurnCredentials.fromJson(Map<String, dynamic> json) {
    final rawUrls = json['urls'];
    final rawUsername = json['username'];
    final rawCredential = json['credential'];
    final rawTtl = json['ttl'];
    final urlsValid = rawUrls is List &&
        rawUrls.isNotEmpty &&
        rawUrls.every((item) => item is String && item.trim().isNotEmpty);
    final ttlValid = rawTtl is num && rawTtl.isFinite && rawTtl > 0;
    if (!urlsValid ||
        rawUsername is! String ||
        rawUsername.trim().isEmpty ||
        rawCredential is! String ||
        rawCredential.trim().isEmpty ||
        !ttlValid) {
      throw const FormatException('TURN 凭证响应格式不正确');
    }
    return TurnCredentials(
      urls: List<String>.unmodifiable(rawUrls.cast<String>()),
      username: rawUsername,
      credential: rawCredential,
      ttl: rawTtl.toInt(),
    );
  }

  final List<String> urls;
  final String username;
  final String credential;

  /// 凭证有效秒数(后端默认 7200)。
  final int ttl;
}

/// TURN 凭证仓库:走现有 [ApiClient](鉴权拦截器已挂在 Dio 上)。
class TurnCredentialsRepository {
  TurnCredentialsRepository(this._api);

  final ApiClient _api;

  /// 申请当前账号的 TURN 临时凭证。
  ///
  /// 返回参数:
  ///   解析校验后的 [TurnCredentials]。
  ///
  /// 异常:
  ///   HTTP/业务错误由 [ApiClient] 翻成 `ApiException`;响应形状不对抛 [FormatException]。
  Future<TurnCredentials> fetch() async {
    final data = await _api.post('/im/call/turn_credentials');
    if (data is! Map) {
      throw const FormatException('TURN 凭证响应格式不正确');
    }
    return TurnCredentials.fromJson(Map<String, dynamic>.from(data));
  }
}

/// 全局 TURN 凭证仓库;测试可 override 成假实现。
final turnCredentialsProvider = Provider<TurnCredentialsRepository>(
  (ref) => TurnCredentialsRepository(ref.watch(apiClientProvider)),
);
