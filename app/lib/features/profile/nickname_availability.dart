import 'dart:async';

import 'package:flutter/foundation.dart';

/// 昵称可用性:与后端 `GET /users/nickname/available` 一对一的状态对象。
///
/// 契约(`docs/api/users.md` §2.14)有三条口径决定了这里的形状:
/// 1. 输入不合法也回 `200`,用 `available=false` + `reason` 表达 —— 所以这里没有
///    「请求失败」的语义,`reason` 才是逐字提示的依据;
/// 2. `degraded=true` 表示服务端走了数据库兜底(布隆过滤器不可用),结果**依然正确**,
///    只是不该给用户「可用」的乐观暗示(不给绿勾);
/// 3. 编辑资料时自己的原昵称对自己算可用 —— 那是服务端的事,客户端不必特判。
class NicknameAvailability {
  /// 构造可用性结果。
  const NicknameAvailability({
    required this.available,
    this.reason,
    this.degraded = false,
  });

  /// 解析 `GET /users/nickname/available` 的响应体。
  ///
  /// 参数说明:
  /// - [json]:响应体(`nickname` / `available` / `reason` / `degraded`)。
  ///
  /// 返回参数:可用性对象;`available` 缺失时按「不可用」处理(宁可多问一次,
  /// 也不要把「没读懂」当成「能用」)。
  factory NicknameAvailability.fromJson(Map<String, dynamic> json) => NicknameAvailability(
        available: json['available'] == true,
        reason: json['reason'] as String?,
        degraded: json['degraded'] == true,
      );

  /// 是否可用。
  final bool available;

  /// 不可用原因:`taken` / `blocked_word` / `too_short` / `too_long` / `invalid_char`。
  ///
  /// 未知取值一律按通用文案展示(不崩、不空白),见 [nicknameReasonText]。
  final String? reason;

  /// 走了数据库兜底:结果可信,但**不要**展示「可用」绿勾(降级期不做乐观暗示)。
  final bool degraded;
}

/// 昵称预检的状态机(口径与 Web 端 `useNicknameCheck` 完全一致)。
enum NicknameCheckKind {
  /// 还没输入 / 输入被清空:不显示任何提示,可提交。
  idle,

  /// 已输入、等待防抖或请求在途:显示进度指示,但**不禁用**提交按钮
  /// (打字时按钮闪烁比「多等 400ms」更烦人)。
  checking,

  /// 可用:非降级时显示「这个昵称还能用」。
  available,

  /// 不可用:按 [NicknameCheckState.reason] 逐字提示,禁用提交。
  unavailable,

  /// 请求失败(断网 / 超时):不阻塞提交,提示稍后自动重试。
  offline,
}

/// 昵称预检的一次判定结果。
class NicknameCheckState {
  const NicknameCheckState._(this.kind, {this.reason, this.degraded = false});

  /// 还没输入。
  const NicknameCheckState.idle() : this._(NicknameCheckKind.idle);

  /// 检测中。
  const NicknameCheckState.checking() : this._(NicknameCheckKind.checking);

  /// 可用;[degraded] 为真时不显示绿勾。
  const NicknameCheckState.available({bool degraded = false})
      : this._(NicknameCheckKind.available, degraded: degraded);

  /// 不可用;[reason] 是服务端给的机器可读原因。
  const NicknameCheckState.unavailable({String? reason})
      : this._(NicknameCheckKind.unavailable, reason: reason);

  /// 请求失败。
  const NicknameCheckState.offline() : this._(NicknameCheckKind.offline);

  /// 状态档。
  final NicknameCheckKind kind;

  /// 不可用原因(仅 [NicknameCheckKind.unavailable] 有值)。
  final String? reason;

  /// 服务端是否走了数据库兜底(仅 [NicknameCheckKind.available] 有意义)。
  final bool degraded;

  /// 提交按钮是否可用:只有「明确不可用」才禁用。
  ///
  /// `checking` / `offline` 都放行 —— 前者只是还没问完,后者是网络问题;提交时的
  /// 硬拦截在服务端(`409` + `40902`),客户端不做二次猜测。
  bool get canSubmit => kind != NicknameCheckKind.unavailable;

  /// 是否该展示「可用」的绿勾:降级期不给乐观暗示。
  bool get showsAvailableHint => kind == NicknameCheckKind.available && !degraded;
}

/// 把服务端的 `reason` 翻成一句可直接展示的中文。
///
/// 文案表是**唯一**的(引导页与编辑资料页共用),未知取值回落到通用文案 ——
/// 契约只列了五种,后端将来加一种也不该让输入框空白。
///
/// 参数说明:
/// - [reason]:`GET /users/nickname/available` 的 `reason` 字段。
///
/// 返回参数:中文提示;`null` / 未知取值时为通用文案。
String nicknameReasonText(String? reason) => switch (reason) {
      'taken' => '这个昵称已被使用',
      'blocked_word' => '昵称包含违规内容',
      'too_short' => '昵称不能为空',
      'too_long' => '昵称最多 20 个字',
      'invalid_char' => '昵称含不可见字符',
      _ => '这个昵称暂时不能用',
    };

/// 昵称输入的实时检测控制器:400ms 防抖 + 丢弃过期响应。
///
/// 为什么是普通类而不是 Riverpod provider:控制器带定时器,生命周期必须跟页面走
/// (离开页面就该停);一个页面一个实例,共享反而会把两个输入框的请求搅在一起。
/// 页面用 [ListenableBuilder] 监听它重建提示行。
///
/// 为什么要有 [generation] 计数:「先发的请求晚回来」在慢网下必然发生,若按到达
/// 顺序覆盖,用户最后看到的是**上一个**输入的结果 —— 那是把「小明啊被占用了」
/// 显示成「小明还能用」。
class NicknameCheckController extends ChangeNotifier {
  /// 构造控制器。
  ///
  /// 参数说明:
  /// - [check]:真正发请求的实现(页面传 `ProfileRepository.checkNickname`);
  /// - [debounce]:停手多久后才发请求,缺省 400ms(契约建议值)。
  NicknameCheckController({
    required this.check,
    this.debounce = const Duration(milliseconds: 400),
  });

  /// 请求实现。
  final Future<NicknameAvailability> Function(String value) check;

  /// 防抖时长。
  final Duration debounce;

  Timer? _timer;

  /// 请求代数:每次「输入变化」或「新请求发出」都自增,响应回来时代数不符就丢。
  int _generation = 0;

  NicknameCheckState _state = const NicknameCheckState.idle();

  /// 当前状态。
  NicknameCheckState get state => _state;

  /// 输入变化:重置计时器,只有停手 [debounce] 之后才真正发请求。
  ///
  /// 参数说明:
  /// - [value]:输入框里的原始文本(这里统一 trim;清空即回到 idle)。
  void onChanged(String value) {
    _timer?.cancel();
    final trimmed = value.trim();
    if (trimmed.isEmpty) {
      // 作废在途请求:清空输入后,任何旧结果都不该再落到提示行上。
      _generation++;
      _set(const NicknameCheckState.idle());
      return;
    }
    _set(const NicknameCheckState.checking());
    _timer = Timer(debounce, () => _run(trimmed));
  }

  /// 页面主动重查一次(「重试」按钮 / 预填后首次进入)。
  ///
  /// 参数说明:
  /// - [value]:当前输入框内容。
  void retry(String value) {
    _timer?.cancel();
    final trimmed = value.trim();
    if (trimmed.isEmpty) {
      _generation++;
      _set(const NicknameCheckState.idle());
      return;
    }
    _set(const NicknameCheckState.checking());
    unawaited(_run(trimmed));
  }

  Future<void> _run(String value) async {
    final generation = ++_generation;
    try {
      final result = await check(value);
      // 过期响应直接丢:用户可能已经又改了几个字。
      if (generation != _generation) return;
      _set(result.available
          ? NicknameCheckState.available(degraded: result.degraded)
          : NicknameCheckState.unavailable(reason: result.reason));
    } catch (_) {
      if (generation != _generation) return;
      // 网络问题不阻塞提交,只提示「稍后会自动重试」。
      _set(const NicknameCheckState.offline());
    }
  }

  void _set(NicknameCheckState next) {
    _state = next;
    notifyListeners();
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }
}
