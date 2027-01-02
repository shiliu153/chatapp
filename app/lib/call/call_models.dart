/// 语音通话客户端的领域模型(2026-12-31 计划 Task 9)。
///
/// 状态机、媒体引擎、控制器与全局界面共用这一份;不把插件枚举(flutter_webrtc /
/// audio_session)漏进模型,单测因此不需要起任何原生插件。
library;

import 'package:flutter/foundation.dart';

import '../im/im_client.dart' show CallPeerProfile;

export '../im/im_client.dart' show CallPeerProfile;

/// 客户端通话阶段(设计 §9.2 / 计划 Task 10)。
enum CallPhase {
  /// 没有通话,也没有待消失的结束文案。
  idle,

  /// 主叫已点呼叫,正在取权限/凭证/发 invite,等 ack。
  inviting,

  /// 主叫 invite 已被服务端受理,等被叫接听(本地 35 秒兜底)。
  ringingOut,

  /// 被叫收到 call_incoming,显示全局来电条(本地 35 秒兜底)。
  incoming,

  /// 已接听/已应答,正在交换 SDP/ICE 与建连(20 秒兜底)。
  connecting,

  /// 媒体已连通(RTC connected),显示计时与静音/扬声器/挂断。
  inCall,

  /// 通话结束,等待用户点「知道了」或自动回到 idle。
  ended,
}

/// 主叫 / 被叫视角。
enum CallDirection { outgoing, incoming }

/// 结束原因(七个合法值与 imserver 契约一致;未知值归一 [hangup],前向兼容)。
enum CallEndReason {
  hangup('hangup'),
  rejected('rejected'),
  cancelled('cancelled'),
  timeout('timeout'),
  peerDisconnected('peer_disconnected'),
  blocked('blocked'),
  answeredElsewhere('answered_elsewhere');

  const CallEndReason(this.wire);

  /// 线上契约字符串(下行 `call_ended.reason`)。
  final String wire;

  /// 把 `call_ended.reason` 归一成枚举;未知值按 [hangup](协议层不归一,控制器归一)。
  static CallEndReason fromWire(String? reason) {
    for (final value in values) {
      if (value.wire == reason) return value;
    }
    return hangup;
  }
}

/// 媒体连接状态(由媒体引擎回调上抛,不直接暴露 flutter_webrtc 的枚举)。
enum CallConnectionState { newState, connecting, connected, disconnected, failed, closed }

/// 通话文案:控制器与界面共用同一份,不各自造;与 Web `CALL_TEXT` 同口径。
abstract final class CallTexts {
  static const String unsupported = '当前环境不支持语音通话';
  static const String micPermission = '需要麦克风权限';
  static const String micPermissionForAccept = '需要麦克风权限才能接听';
  static const String connectFailed = '无法建立语音连接，请检查网络';
  static const String actionFailed = '操作失败，请重试';
  static const String selfCall = '不能呼叫自己';
  static const String calling = '正在呼叫…';
  static const String connecting = '正在连接…';
  static const String ringingTitle = '语音来电';
  static const String invitation = '邀请你进行语音通话';
  static const String peerFallback = '对方';
  static const String ended = '通话已结束';
  static const String cancelled = '已取消呼叫';
  static const String rejected = '已拒绝来电';
  static const String rejectedByPeer = '对方已拒绝';
  static const String cancelledByPeer = '对方已取消';
  static const String notAnswered = '对方未接听';
  static const String missed = '未接听';
  static const String answeredElsewhere = '已在其他设备接听';
  static const String peerDisconnected = '连接已断开';
  static const String blocked = '通话已中断';
  static const String hangup = '通话已结束';
}

/// 结束原因 → 中文文案(主叫/被叫对 timeout 的措辞不同)。
String callEndedText(CallEndReason reason, CallDirection? direction) {
  switch (reason) {
    case CallEndReason.answeredElsewhere:
      return CallTexts.answeredElsewhere;
    case CallEndReason.rejected:
      return CallTexts.rejectedByPeer;
    case CallEndReason.cancelled:
      return CallTexts.cancelledByPeer;
    case CallEndReason.timeout:
      return direction == CallDirection.incoming ? CallTexts.missed : CallTexts.notAnswered;
    case CallEndReason.peerDisconnected:
      return CallTexts.peerDisconnected;
    case CallEndReason.blocked:
      return CallTexts.blocked;
    case CallEndReason.hangup:
      return CallTexts.hangup;
  }
}

/// 通话界面/控制器的状态快照(不可变;每次迁移用 [copyWith] 生成新实例)。
@immutable
class CallState {
  const CallState({
    this.phase = CallPhase.idle,
    this.callId = '',
    this.peerId = '',
    this.peerProfile,
    this.direction,
    this.endReason,
    this.errorText = '',
    this.muted = false,
    this.speakerOn = false,
    this.elapsedSeconds = 0,
    this.supported = true,
  });

  final CallPhase phase;

  /// 32 位小写十六进制通话 id;未生成/已清理时为空串。
  final String callId;

  /// 对端 IM id(如 `u9`)。
  final String peerId;

  /// 来电时服务端回库填的对方资料;主叫在接通前为 null。
  final CallPeerProfile? peerProfile;

  final CallDirection? direction;

  /// 结束后归一的原因;非结束态为 null。
  final CallEndReason? endReason;

  /// 中文提示:失败原因 / 结束文案 / 回到 idle 后保留的提示。
  final String errorText;

  final bool muted;

  /// 扬声器是否开启(false = 听筒/默认路由)。
  final bool speakerOn;

  /// 从媒体 connected 起累计的秒数(每秒 +1,不依赖 DateTime.now)。
  final int elapsedSeconds;

  /// 当前平台/控制器是否支持语音通话(测试可 override 平台能力)。
  final bool supported;

  /// 是否有进行中的通话(incoming 也在内;ended 与 idle 不算)。
  bool get isActive => phase != CallPhase.idle && phase != CallPhase.ended;

  /// 界面展示的对方名字:昵称优先,未知回落 peerId,再回落「对方」。
  String get displayName {
    final nickname = peerProfile?.nickname.trim() ?? '';
    if (nickname.isNotEmpty) return nickname;
    if (peerId.isNotEmpty) return peerId;
    return CallTexts.peerFallback;
  }

  /// 对方头像地址;空串表示没有头像(头像组件回落到首字)。
  String get avatarUrl => peerProfile?.avatar.trim() ?? '';

  static const Object _unset = Object();

  /// 换若干字段;可空字段(peerProfile/direction/endReason)传 null 可显式清空。
  CallState copyWith({
    CallPhase? phase,
    String? callId,
    String? peerId,
    Object? peerProfile = _unset,
    Object? direction = _unset,
    Object? endReason = _unset,
    String? errorText,
    bool? muted,
    bool? speakerOn,
    int? elapsedSeconds,
    bool? supported,
  }) =>
      CallState(
        phase: phase ?? this.phase,
        callId: callId ?? this.callId,
        peerId: peerId ?? this.peerId,
        peerProfile: identical(peerProfile, _unset)
            ? this.peerProfile
            : peerProfile as CallPeerProfile?,
        direction: identical(direction, _unset)
            ? this.direction
            : direction as CallDirection?,
        endReason: identical(endReason, _unset)
            ? this.endReason
            : endReason as CallEndReason?,
        errorText: errorText ?? this.errorText,
        muted: muted ?? this.muted,
        speakerOn: speakerOn ?? this.speakerOn,
        elapsedSeconds: elapsedSeconds ?? this.elapsedSeconds,
        supported: supported ?? this.supported,
      );
}
