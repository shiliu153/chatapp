/// IM 领域模型与客户端接口。
///
/// 真实实现只有自建一套(`self_im_client.dart`);腾讯分支已于 2026-11-08 删除。
library;

import 'im_bootstrap.dart';
import 'voice_transcode.dart';

enum ChatMessageKind { text, matchNotice, banNotice, image, voice, sticker, other }

/// 「系统通知」固定 IM 账号(与后端 im/client.py::SYSTEM_NOTICE_IDENTIFIER 是跨栈契约)。
const systemNoticePeerId = 'system_notice';

/// IM id → 账号 id:'u' + user_id(与后端 `User.im_user_id` 是跨栈契约)。
/// 在线状态等公开信息靠它解析,**不依赖配对缓存**;解析不出来(如系统通知)返回 null。
int? userIdFromImId(String imUserId) {
  if (!imUserId.startsWith('u')) return null;
  return int.tryParse(imUserId.substring(1));
}

/// 账号在另一台设备登录(被 imserver 踢下线)时给用户的提示。
///
/// 也是 `kicked` 帧**未知 reason** 的兜底文案:服务端将来加新 reason 时,老客户端
/// 必须落到这句话,而不是空白或崩溃(前向兼容,见 [kickedOfflineMessageFor])。
const kickedOfflineMessage = '账号已在其他设备登录,请重新登录';

/// `kicked` 帧的合法 reason 值(与 imserver `kicked_frame` / `imserver/tests/fixtures/ws`
/// 是同一份跨栈契约,改值必须四端同一次改动内一起改)。
///
/// 只有这四个值会出现在线上帧里;客户端**不认识的任何值**都按 [kickedOfflineMessage]
/// 处理,所以服务端加新值不会让老客户端显示空白。
const kickedReasonMultiDevice = 'multi_device';
const kickedReasonBanned = 'banned';
const kickedReasonDeleted = 'deleted';
const kickedReasonRevoked = 'revoked';

/// 把 `kicked` 帧的 reason 翻成登录页提示文案。
///
/// 参数说明:
///   reason: 服务端 `kicked` 帧里的 `reason`;缺字段 / 空串 / 未知值都算未知。
///
/// 返回参数:
///   给用户看的中文提示。[kickedReasonMultiDevice] 与**未知值**共用同一句通用文案。
///
/// 使用示例:
///   `forceLogout(kickedOfflineMessageFor(event.reason))`(见 `im_manager.dart`)
///
/// 备注信息:
///   未知值必须回落到 [kickedOfflineMessage](审查口径:新 reason 上线时老客户端只难看
///   一点,不能空白)。`banned` / `deleted` 各自独立,别合并成一句 —— 封禁与注销对用户
///   的意义不同(见 issue #789 的纪律 1)。
String kickedOfflineMessageFor(String? reason) {
  if (reason == kickedReasonRevoked) return '你已退出所有设备,请重新登录';
  if (reason == kickedReasonBanned) return '账号已被封禁';
  if (reason == kickedReasonDeleted) return '账号已注销';
  return kickedOfflineMessage;
}

/// 引用快照(批次 L-2):被引用消息的**服务端摘要**。
///
/// 为什么客户端不自己拼:让客户端传快照等于允许任何人伪造「对方说过 X」。
/// 上行只发 `ref_msg_id`,这里的内容全部由服务端回库查后生成。
class QuoteRef {
  const QuoteRef({
    required this.msgId,
    required this.from,
    required this.kind,
    required this.text,
    required this.revoked,
  });

  /// 被引用消息的 id(数字;下行 `ref.msg_id`)。
  final int msgId;

  /// 被引用消息的发送者 IM id(如 `u9`),用来判断引用块该署谁的名。
  final String from;

  /// `text` / `image` / `voice` / `custom`(贴纸)。
  final String kind;

  /// 摘要:文本取前 120 字,图片/语音/贴纸是 `[图片]` / `[语音]` / `[贴纸]`;
  /// 已撤回时为空串。
  final String text;

  /// 被引用消息已撤回:引用块只显示「消息已撤回」,不显示原文。
  final bool revoked;

  /// 引用块里的摘要文案。
  String get displayText {
    if (revoked) return '消息已撤回';
    return text.isEmpty ? '[消息]' : text;
  }

  /// 从下行 `ref` 对象解析。
  ///
  /// Args:
  ///   json: 下行帧 / 历史接口里的 `ref` 对象。
  ///
  /// Returns:
  ///   引用快照模型。
  factory QuoteRef.fromJson(Map<String, dynamic> json) => QuoteRef(
        msgId: (json['msg_id'] as num?)?.toInt() ?? 0,
        from: json['from'] as String? ?? '',
        kind: json['kind'] as String? ?? 'text',
        text: json['text'] as String? ?? '',
        revoked: json['revoked'] == true,
      );
}

/// 我在输入框里选中的引用目标(批次 L-2):只活在当前会话,发送后即清空。
class QuoteTarget {
  const QuoteTarget({required this.msgId, required this.from, required this.text});

  /// 被引用消息 id(上行 `ref_msg_id`)。
  final int msgId;

  /// 被引用消息的发送者 IM id(引用条上署名用)。
  final String from;

  /// 本地摘要(引用条上展示);**上行不发送它**,服务端会自己生成快照。
  final String text;
}

class ChatMessage {
  const ChatMessage({
    required this.msgId,
    required this.peerId,
    required this.isSelf,
    required this.timestamp,
    required this.kind,
    this.seq = 0,
    this.text = '',
    this.isPending = false,
    this.isFailed = false,
    this.isTranscoding = false,
    this.localPath,
    this.imageUrl,
    this.imageLargeUrl,
    this.voiceUrl,
    this.voiceDurationMs = 0,
    this.stickerId,
    this.isRevoked = false,
    this.ref,
  });

  final String msgId;

  /// 会话内序号(由 imserver 解析)。回溯翻页要用。
  final int seq;

  /// 对端的 IM id,如 'u9'。
  final String peerId;
  final bool isSelf;

  /// 毫秒时间戳(SDK 是秒,映射时转过)。
  final int timestamp;
  final ChatMessageKind kind;
  final String text;

  /// 本地先上屏、服务器回执还没回来。
  final bool isPending;

  /// 发送失败(可点重发)。
  final bool isFailed;

  /// 语音正在服务端排队转码(M-3):上传已被受理(202),还没拿到可播放地址。
  ///
  /// 与 [isPending] 并存 —— 它仍然是「没发出去」,只是原因从「等回执」变成了「等转码」,
  /// 界面据此把状态词从「发送中」换成「处理中」。
  final bool isTranscoding;

  /// 图片消息的本机文件(发送中先上屏;接收方通常为 null)。
  final String? localPath;

  /// 远程缩略图(气泡里展示用)。
  final String? imageUrl;

  /// 远程原图(全屏查看用)。
  final String? imageLargeUrl;

  /// 语音消息的远程地址(播放用)。
  final String? voiceUrl;

  /// 语音时长(毫秒),气泡宽度与秒数展示用。
  final int voiceDurationMs;

  /// 贴纸 id(如 `sticker_01`)。只有 [ChatMessageKind.sticker] 有值;
  /// 资源在客户端本地(`assets/stickers/<id>.png`),消息里只传 id。
  final String? stickerId;

  /// 已被撤回(自己撤回或对方撤回):界面渲染成居中灰字,不再显示内容。
  final bool isRevoked;

  /// 引用快照(批次 L-2):这条消息引用的是哪条、摘要是什么。
  ///
  /// 为 null = 没有引用。**上行只发 `ref_msg_id`**,这里的快照一律由服务端生成。
  final QuoteRef? ref;

  ChatMessage copyWith({bool? isPending, bool? isFailed, bool? isTranscoding,
          String? imageUrl, bool? isRevoked,
      String? voiceUrl, int? voiceDurationMs, String? stickerId, QuoteRef? ref}) =>
      ChatMessage(
        msgId: msgId,
        seq: seq,
        peerId: peerId,
        isSelf: isSelf,
        timestamp: timestamp,
        kind: kind,
        text: text,
        isPending: isPending ?? this.isPending,
        isFailed: isFailed ?? this.isFailed,
        isTranscoding: isTranscoding ?? this.isTranscoding,
        localPath: localPath,
        imageUrl: imageUrl ?? this.imageUrl,
        imageLargeUrl: imageLargeUrl,
        voiceUrl: voiceUrl ?? this.voiceUrl,
        voiceDurationMs: voiceDurationMs ?? this.voiceDurationMs,
        stickerId: stickerId ?? this.stickerId,
        isRevoked: isRevoked ?? this.isRevoked,
        ref: ref ?? this.ref,
      );
}

/// 会话的两个个人偏好(批次 N):服务端**回读实库**后的真实值,不是请求回显。
///
/// 都是单方设置:只影响我这边的列表,对端看不到,也不产生消息。
class ImConversationFlags {
  const ImConversationFlags({required this.pinned, required this.muted});

  /// 从 `POST /im/api/conversations/flags` 的响应解析。
  ///
  /// Args:
  ///   json: 响应体 `{"pinned": bool, "muted": bool}`。
  ///
  /// Returns:
  ///   置顶 / 免打扰两个开关;**缺字段按 false 兜底**(兼容老 imserver)。
  factory ImConversationFlags.fromJson(Map<String, dynamic> json) => ImConversationFlags(
        pinned: json['pinned'] == true,
        muted: json['muted'] == true,
      );

  /// 是否置顶(排序由服务端负责,客户端只管展示)。
  final bool pinned;

  /// 是否免打扰(客户端展示语义:静音图标 + 未读只显示灰点)。
  final bool muted;
}

class ImConversation {
  const ImConversation({
    required this.peerId,
    required this.unreadCount,
    this.showName,
    this.faceUrl,
    this.lastMessage,
    this.peerReadSeq = 0,
    this.pinned = false,
    this.muted = false,
  });

  final String peerId;
  final int unreadCount;

  /// IM 侧的名字/头像:昵称已由后端同步(改昵称 → portrait_set),展示优先本地 matches 缓存。
  final String? showName;
  final String? faceUrl;
  final ChatMessage? lastMessage;

  /// **对端**读到哪(0 = 从没读过)。`seq <= peerReadSeq` 的我方消息算已读。
  /// 与 `unreadCount`(我没读的条数)是两条独立链路,别混。
  final int peerReadSeq;

  /// 是否置顶(批次 N)。**列表顺序以服务端为准**,客户端不自己再排一遍。
  /// 老服务端不下发这个字段 → 按 false 兜底。
  final bool pinned;

  /// 是否免打扰(批次 N)。语义只在客户端:静音图标 + 未读只显示灰点。
  final bool muted;

  /// 换若干字段,其余原样保留(跨端已读同步 K-3、标志位回读批次 N 用)。
  ///
  /// Args:
  ///   unreadCount: 新的未读条数;省略则保持原值。
  ///   pinned: 新的置顶状态;省略则保持原值。
  ///   muted: 新的免打扰状态;省略则保持原值。
  ///
  /// Returns:
  ///   新的 [ImConversation] 实例(模型不可变,不就地改)。
  ImConversation copyWith({int? unreadCount, bool? pinned, bool? muted}) => ImConversation(
        peerId: peerId,
        unreadCount: unreadCount ?? this.unreadCount,
        showName: showName,
        faceUrl: faceUrl,
        lastMessage: lastMessage,
        peerReadSeq: peerReadSeq,
        pinned: pinned ?? this.pinned,
        muted: muted ?? this.muted,
      );
}

sealed class ImEvent {
  const ImEvent();
}

class ImNewMessage extends ImEvent {
  const ImNewMessage(this.message);
  final ChatMessage message;
}

/// 会话列表有变化(新会话/新消息/已读/删除)。
class ImConversationsChanged extends ImEvent {
  const ImConversationsChanged();
}

/// 消息被撤回(自己撤回或对方撤回都走这里)。
class ImMessageRevoked extends ImEvent {
  const ImMessageRevoked(this.msgId);
  final String msgId;
}

/// 对端读到了 `seq`(已读回执)。**只增不减**:收到更小的值直接忽略。
class ImPeerRead extends ImEvent {
  const ImPeerRead({required this.peerId, required this.seq});
  final String peerId;
  final int seq;
}

/// **我**在另一台设备上把与 [peerId] 的会话读到了 [seq](多端在线 K-3)。
///
/// 与 [ImPeerRead] 的区别是视角:[ImPeerRead] 是「**对端**读到 seq」,用来把我方气泡
/// 标成「已读」;这个是「**我自己**在另一台设备上读到 seq」,收帧端只把自己这边的
/// 未读清零,**绝不能**拿去推进「对端读到哪」——那会变成假已读。
class ImSelfRead extends ImEvent {
  const ImSelfRead({required this.peerId, required this.seq});
  final String peerId;
  final int seq;
}

/// **我**在另一台设备上删除了与 [peerId] 的会话(多端在线 K-3)。
///
/// 只发给我自己的其他端:删会话是单方行为,对方不会收到这个事件。
class ImConversationDeleted extends ImEvent {
  const ImConversationDeleted(this.peerId);
  final String peerId;
}

/// 对端 [peerId] 正在输入(批次 L-1)。
///
/// **可丢信号**:服务端不落库、不补拉、超限静默丢弃,所以收不到是常态。
/// 客户端只该把它当成「最近 5 秒对方在打字」的瞬时提示,不能拿它推断任何
/// 持久状态(比如「对方在不在」——那是在线状态的事)。
class ImTyping extends ImEvent {
  const ImTyping({required this.peerId});
  final String peerId;
}

/// 语音通话对端资料(下行 `call_incoming.from_profile`)。
///
/// 资料由服务端查库填充,客户端不自行拼(2026-12-31 语音通话);缺字段按空串兜底。
class CallPeerProfile {
  const CallPeerProfile({this.nickname = '', this.avatar = ''});

  /// 从 `from_profile` 对象解析。
  ///
  /// Args:
  ///   json: 下行帧里的 `from_profile`(或响应里的同名字段)。
  ///
  /// Returns:
  ///   通话对端资料模型。
  factory CallPeerProfile.fromJson(Map<String, dynamic> json) => CallPeerProfile(
        nickname: json['nickname'] as String? ?? '',
        avatar: json['avatar'] as String? ?? '',
      );

  final String nickname;
  final String avatar;
}

/// 收到来电(下行 `call_incoming`,2026-12-31 语音通话)。
///
/// 只有声明了 `call_audio` 能力的连接才会收到;[fromProfile] 由服务端查库填充,
/// 不信任客户端自报资料。[ts] 是服务端毫秒时间戳。
class ImCallIncoming extends ImEvent {
  const ImCallIncoming({
    required this.callId,
    required this.from,
    required this.fromProfile,
    required this.ts,
  });

  final String callId;
  final String from;
  final CallPeerProfile fromProfile;
  final int ts;
}

/// 被叫已接听(下行 `call_answered`,只发给主叫绑定连接)。
class ImCallAnswered extends ImEvent {
  const ImCallAnswered({required this.callId, required this.peer});

  final String callId;

  /// 被叫 IM id(如 `u9`)。
  final String peer;
}

/// 对端转发的 WebRTC 信令(下行 `call_signal`,可丢信号)。
class ImCallSignal extends ImEvent {
  const ImCallSignal({required this.callId, required this.signal});

  final String callId;

  /// 不透明信令对象(如 `{kind: offer, sdp: ...}` / `{kind: candidate, ...}`)。
  final Map<String, dynamic> signal;
}

/// 通话结束(下行 `call_ended`)。
///
/// [reason] 原样保留服务端给的字符串(七个合法值见跨栈契约);未知值由通话控制器
/// 按 `hangup` 映射文案,协议层不做归一化。
class ImCallEnded extends ImEvent {
  const ImCallEnded({required this.callId, required this.reason});

  final String callId;
  final String reason;
}

class ImSigExpired extends ImEvent {
  const ImSigExpired();
}

/// 被 imserver 踢下线(同端互顶 / 封禁 / 注销 / 退出所有设备)。
///
/// [reason] 原样来自 `kicked` 帧的 `data.reason`,文案映射走 [kickedOfflineMessageFor];
/// 为空或未知值一律按「其他设备登录」处理(前向兼容)。
class ImKickedOffline extends ImEvent {
  const ImKickedOffline({this.reason});

  /// 服务端给的下线原因(见 `kickedReason*` 常量);老服务端不给时为 `null`。
  final String? reason;
}

/// IM 调用返回非零错误码时抛;code 是 imserver 的业务码(如 40101 登录过期)。
class ImException implements Exception {
  const ImException(this.code, this.message);

  final int code;
  final String message;

  @override
  String toString() => 'ImException($code, $message)';
}

class ImCapabilities {
  const ImCapabilities({
    required this.image,
    this.search = false,
    this.voice = false,
    this.readReceipt = false,
  });
  final bool image;

  /// 是否支持聊天记录搜索(当前自建实现支持)。
  final bool search;

  /// 是否支持语音消息(当前自建实现支持)。
  final bool voice;

  /// 是否支持已读回执(自建实现支持;没有「对方读到哪」时不要显示假状态)。
  final bool readReceipt;
}

/// 一条搜索命中(只可能是文本消息)。
class ImSearchHit {
  const ImSearchHit({
    required this.msgId,
    required this.seq,
    required this.peerId,
    required this.text,
    required this.timestamp,
    this.peerName,
    this.peerAvatar,
  });

  final String msgId;

  /// 会话内序号(回溯翻页用)。
  final int seq;

  /// 对端 IM id,如 'u9'。
  final String peerId;
  final String text;

  /// 毫秒时间戳。
  final int timestamp;
  final String? peerName;
  final String? peerAvatar;
}

/// 一页搜索结果。
class ImSearchResult {
  const ImSearchResult({required this.items, required this.hasMore});
  final List<ImSearchHit> items;
  final bool hasMore;
}

abstract class ImClient {
  /// 消息/会话/登录态事件流,ImManager 与聊天控制器都订阅它。
  Stream<ImEvent> get events;

  /// 当前后端支持的能力(自建暂不支持图片)。
  ImCapabilities get capabilities;

  /// 初始化 SDK/连接参数;重复调用要幂等。
  Future<void> init(ImBootstrap bootstrap);

  Future<void> login({required String userId, required String token});

  Future<void> logout();

  /// 全部会话,按最近消息时间倒序。
  Future<List<ImConversation>> fetchConversations();

  /// 单聊历史消息,按时间正序(旧 → 新);[beforeSeq] 用于往前翻页。
  Future<List<ChatMessage>> fetchHistory(String peerId, {int count = 50, int? beforeSeq});

  /// 搜索聊天记录(不支持时抛 [ImException] 42202)。
  Future<ImSearchResult> searchMessages(String keyword, {int limit = 20, String? beforeId}) =>
      throw const ImException(42202, '当前聊天服务暂不支持搜索');

  /// 发送文本。
  ///
  /// Args:
  ///   peerId: 对端 IM id。
  ///   text: 正文。
  ///   clientMsgId: 幂等 id(重发时复用同一条)。
  ///   refMsgId: 引用回复时被引用消息的 id(批次 L-2)。**只传 id**,
  ///     被引用内容由服务端回库查并生成快照 —— 客户端传内容没有入口。
  Future<ChatMessage> sendText({required String peerId, required String text,
      String? clientMsgId, int? refMsgId});

  Future<ChatMessage> sendImage({required String peerId, required String imagePath,
      int? refMsgId});

  /// 发送语音(不支持时抛 [ImException] 42202)。
  ///
  /// Args:
  ///   peerId: 对端 IM id。
  ///   localPath: 本地录音文件。
  ///   durationMs: 客户端测得的时长(服务端 ffprobe 会复核)。
  ///   refMsgId: 引用回复时被引用消息的 id。
  ///   onTranscode: 转码进度回调(M-3)。服务端抢不到转码槽时上传改走异步,这里是
  ///     唯一的通知口 —— 界面据 `onQueued` 把气泡打成「处理中」,`cancelled` 让轮询收工。
  Future<ChatMessage> sendVoice({required String peerId, required String localPath,
      required int durationMs, int? refMsgId, VoiceTranscodeHook? onTranscode}) =>
      throw const ImException(42202, '当前聊天服务暂不支持语音');

  /// 发送贴纸(不支持时抛 [ImException] 42202)。
  ///
  /// 贴纸复用 imserver 的 `kind=2 custom`(批次 J),载荷只有
  /// `{"type":"sticker","id":<id>}`;资源本身在客户端本地,消息里不传图。
  Future<ChatMessage> sendSticker({required String peerId, required String stickerId,
          int? refMsgId}) =>
      throw const ImException(42202, '当前聊天服务暂不支持贴纸');

  /// 批量删除**我这一侧**的消息(批次 T-2)。
  ///
  /// 语义与单条删除完全一致:只影响我这边 —— 消息本体不动、不通知对端、对端历史里
  /// 还在、不可恢复。走 imserver 的 HTTP `POST /im/api/messages/delete`
  /// (契约见 `docs/ops/imserver.md` §21),**零 WS 帧改动**。
  ///
  /// 调用方负责把「本地乐观消息」(msgId 以 `local-` 开头、服务端根本不知道的)
  /// 挡在外面 —— 服务端只认数字 id,传进来会整批 42201。
  ///
  /// Args:
  ///   msgIds: 消息 id 列表,非空且 ≤ 50 条(超限服务端回 400 + 42201)。
  ///
  /// Throws:
  ///   [ImException]:不支持时 42202;服务端校验失败 42201;限流 42901。
  Future<void> deleteMessages(List<String> msgIds) =>
      throw const ImException(42202, '当前聊天服务暂不支持删除消息');

  /// 删除单条本地消息(对方不受影响);本地未发出的消息可直接忽略此调用。
  ///
  /// 只是 [deleteMessages] 的单条便捷形式 —— 批量与单条走**同一条**链路,
  /// 免得两处口径分叉(比如批量删了不通知、单条删了又走另一套)。
  Future<void> deleteMessage(ChatMessage message) => deleteMessages([message.msgId]);

  /// 撤回已发送消息(时限 2 分钟,超时抛 [ImException])。
  Future<void> revokeMessage(String msgId);

  /// 该 SDK 版本无原生重发:等价于用原内容重新发送(引用关系一并带回去)。
  ///
  /// Args:
  ///   message: 待重发的消息(失败态的那条)。
  ///   onTranscode: 语音转码进度回调,原样转交给 [sendVoice](其它类型忽略)。
  Future<ChatMessage> resend(ChatMessage message, {VoiceTranscodeHook? onTranscode}) {
    final refMsgId = message.ref?.msgId;
    if (message.kind == ChatMessageKind.image && message.localPath != null) {
      return sendImage(peerId: message.peerId, imagePath: message.localPath!,
          refMsgId: refMsgId);
    }
    if (message.kind == ChatMessageKind.voice && message.localPath != null) {
      return sendVoice(peerId: message.peerId, localPath: message.localPath!,
          durationMs: message.voiceDurationMs, refMsgId: refMsgId,
          onTranscode: onTranscode);
    }
    if (message.kind == ChatMessageKind.sticker && message.stickerId != null) {
      return sendSticker(peerId: message.peerId, stickerId: message.stickerId!,
          refMsgId: refMsgId);
    }
    return sendText(peerId: message.peerId, text: message.text, refMsgId: refMsgId);
  }

  Future<void> markConversationRead(String peerId);

  /// 告诉服务端「我在跟 [peerId] 聊天,正在输入」(批次 L-1)。
  ///
  /// 只发一次**信号**,不产生消息:服务端不落库、不 ack,超限或未配对时**静默丢弃**。
  /// 因此这里**不抛异常、不返回结果** —— 调用方(聊天控制器)按 3 秒节流调用即可,
  /// 失败与否都不该影响用户正在打的字。
  Future<void> sendTyping(String peerId);

  /// 发起 1 对 1 语音通话(上行 `call_invite`,带 `id` 等 ack)。
  ///
  /// Args:
  ///   to: 对端 IM id(形如 `u2`)。
  ///   callId: 32 位小写十六进制通话 id。
  ///
  /// Throws:
  ///   [ImException]:服务端拒绝(40302 / 42201 / 42901)或 5 秒未回 ack(50001)。
  Future<void> inviteCall({required String to, required String callId});

  /// 接听当前来电(上行 `call_accept`,带 `id` 等 ack)。
  ///
  /// Args:
  ///   callId: 来电的通话 id。
  Future<void> acceptCall({required String callId});

  /// 拒绝当前来电(上行 `call_reject`,带 `id` 等 ack)。
  Future<void> rejectCall({required String callId});

  /// 主叫在响铃阶段取消呼叫(上行 `call_cancel`,带 `id` 等 ack)。
  Future<void> cancelCall({required String callId});

  /// 已接听后挂断(上行 `call_end`,带 `id` 等 ack)。
  Future<void> endCall({required String callId});

  /// 发送 WebRTC 信令(上行 `call_signal`,无 `id`、不等 ack、不抛错)。
  ///
  /// Args:
  ///   callId: 通话 id。
  ///   signal: 不透明信令对象(offer / answer / candidate)。
  Future<void> sendCallSignal({required String callId, required Map<String, dynamic> signal});

  /// 置顶 / 免打扰某个会话(批次 N)。
  ///
  /// 走 imserver 的 HTTP `POST /im/api/conversations/flags`(不加 WS 帧:这是低频
  /// 写操作,加帧要三端同改 fixture)。**只改自己这一行**,对端看不到。
  ///
  /// Args:
  ///   peerId: 会话对端的 IM id(形如 `u9`)。
  ///   pinned: 置顶开关;**null = 这一项不改**(与 `false` 不同)。
  ///   muted: 免打扰开关;**null = 这一项不改**。
  ///
  /// Returns:
  ///   服务端回读实库后的真实值(不是请求回显)。
  ///
  /// Throws:
  ///   [ImException]:不支持时 42202;会话不存在时 40401;限流 42901。
  Future<ImConversationFlags> setConversationFlags(String peerId,
          {bool? pinned, bool? muted}) =>
      throw const ImException(42202, '当前聊天服务暂不支持会话置顶');

  /// 删除本机会话(拉黑后清理用;对方设备上的会话不受影响)。
  Future<void> deleteConversation(String peerId);
}
