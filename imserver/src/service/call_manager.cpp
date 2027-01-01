/*********************************************************************************************************************
* chat_app 自建 IM 服务端（imserver）是本项目唯一的 IM 后端，C++20 实现，对外提供 WebSocket :9100 与 HTTP :9101
* Copyright (c) 2026 shiliu153
*
* 本文件是 chat_app 自建 IM 服务端的一部分
*
* 额外注明：
* 本文件使用 MIT 开源许可证协议 许可申明英文版见仓库根目录 LICENSE 文件
* 欢迎各位使用并传播本程序 但修改内容时必须保留作者的版权声明（即本声明）
*
* 文件名称          src/service/call_manager.cpp
* 项目名称          chat_app / imserver
* 公司名称          个人项目（shiliu153）
* 版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
* 开发环境          CMake 3.22 + g++ (C++20) Linux x86_64
* 适用平台          Linux x86_64 服务端
* 仓库地址          https://github.com/shiliu153/chatapp
*
* 修改记录
* 日期              作者               备注
* 2026-12-31        shiliu153          新增语音通话内存状态机 CallManager 实现
********************************************************************************************************************/
#include "service/call_manager.h"

#include <boost/system/error_code.hpp>

#include <chrono>
#include <utility>

#include "net/frames.h"
#include "util/im_id.h"
#include "util/metrics.h"

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     把 CallEndReason 转成契约里的 reason 字符串
// 参数说明     reason           结束原因枚举
// 返回参数     std::string      七个合法 reason 字符串之一
// 使用示例     call_end_reason_str(CallEndReason::Hangup);
// 备注信息     与 App/Web/fixture 是同一份跨栈契约 不得自造字符串
//-------------------------------------------------------------------------------------------------------------------
std::string call_end_reason_str(CallEndReason reason) {
  switch (reason) {
    case CallEndReason::Hangup:
      return "hangup";
    case CallEndReason::Rejected:
      return "rejected";
    case CallEndReason::Cancelled:
      return "cancelled";
    case CallEndReason::Timeout:
      return "timeout";
    case CallEndReason::PeerDisconnected:
      return "peer_disconnected";
    case CallEndReason::Blocked:
      return "blocked";
    case CallEndReason::AnsweredElsewhere:
      return "answered_elsewhere";
  }
  return "hangup";
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     构造通话状态机 绑定 io 上下文与传输层
// 参数说明     io               IO 上下文 用于响铃定时器
//              transport        传输层 由 SessionRegistry 实现
//              ring_timeout     响铃超时时长 默认 30 秒
//              signal_max_bytes signal 序列化字节上限 默认 16384
// 返回参数     void             无返回值
// 使用示例     CallManager calls(io, registry, std::chrono::milliseconds(30000), 16384);
// 备注信息     只保存引用与参数 不启动任何定时器
//-------------------------------------------------------------------------------------------------------------------
CallManager::CallManager(boost::asio::io_context& io, CallTransport& transport,
                         std::chrono::milliseconds ring_timeout, std::size_t signal_max_bytes)
    : io_(io), transport_(transport), ring_timeout_(ring_timeout),
      signal_max_bytes_(signal_max_bytes) {}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     析构通话状态机并取消所有响铃定时器
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     CallManager 在 io_context 停止后析构
// 备注信息     取消定时器并清空内存态 不向客户端发帧
//-------------------------------------------------------------------------------------------------------------------
CallManager::~CallManager() {
  const std::lock_guard<std::mutex> lock(mutex_);
  for (auto& entry : calls_) {
    if (entry.second->ring_timer) {
      entry.second->ring_timer->cancel();
      entry.second->ring_timer.reset();
    }
  }
  calls_.clear();
  by_uid_.clear();
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     发起通话 登记 ringing 并向被叫所有支持通话连接发 call_incoming
// 参数说明     caller_uid       主叫账号 id
//              caller_session   主叫发起连接 id
//              callee_uid       被叫账号 id
//              call_id          32 位小写十六进制通话 id
//              from_profile     主叫资料对象 由调用方回库查询后传入
// 返回参数     CallStatus       成功 ok=true;失败带业务码与中文提示
// 使用示例     CallStatus status = calls.invite(uid, session_id, to_uid, call_id, profile);
// 备注信息     重复同 (call_id, to, 发送连接) 幂等成功且不重发帧;成功后占双方 uid 并启动响铃定时器
//-------------------------------------------------------------------------------------------------------------------
CallStatus CallManager::invite(uint64_t caller_uid, uint64_t caller_session,
                               uint64_t callee_uid, const std::string& call_id,
                               const nlohmann::json& from_profile) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    if (caller_uid == 0 || callee_uid == 0) {
      return {false, 42201, "通话参数不合法"};
    }
    if (caller_uid == callee_uid) {
      return {false, 42201, "不能呼叫自己"};
    }
    const auto existing = calls_.find(call_id);
    if (existing != calls_.end()) {
      const auto& call = existing->second;
      if (call->caller_uid == caller_uid && call->caller_session == caller_session &&
          call->callee_uid == callee_uid) {
        return {true, 0, ""};
      }
      return {false, 42201, "通话已存在"};
    }
    if (by_uid_.find(caller_uid) != by_uid_.end()) {
      return {false, 42201, "你正在通话中"};
    }
    if (by_uid_.find(callee_uid) != by_uid_.end()) {
      return {false, 42201, "对方正在通话中"};
    }
    const auto targets = transport_.capable_sessions(callee_uid);
    if (targets.empty()) {
      return {false, 42201, "对方不在线或版本不支持语音通话"};
    }
    auto call = std::make_shared<Call>();
    call->call_id = call_id;
    call->caller_uid = caller_uid;
    call->callee_uid = callee_uid;
    call->caller_session = caller_session;
    call->state = CallState::Ringing;
    call->ring_timer = std::make_shared<boost::asio::steady_timer>(io_, ring_timeout_);
    const int64_t ts = std::chrono::duration_cast<std::chrono::milliseconds>(
                           std::chrono::system_clock::now().time_since_epoch())
                           .count();
    const auto frame = call_incoming_frame(call_id, peer_id(caller_uid), from_profile, ts);
    for (const auto target : targets) {
      outbound.emplace_back(target, frame);
    }
    calls_.emplace(call_id, call);
    by_uid_[caller_uid] = call_id;
    by_uid_[callee_uid] = call_id;
    metrics::call_invite_total.fetch_add(1, std::memory_order_relaxed);
    call->ring_timer->async_wait([this, call_id](const boost::system::error_code& ec) {
      if (ec) return;
      on_ring_timeout(call_id);
    });
  }
  deliver(outbound);
  return {true, 0, ""};
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     接听来电 第一个成功者绑定 callee_session 并通知主叫
// 参数说明     uid              接听者账号 id 必须是被叫
//              session_id       接听设备连接 id
//              call_id          通话 id
// 返回参数     CallStatus       成功 ok=true;失败带业务码与中文提示
// 使用示例     CallStatus status = calls.accept(uid, session_id, call_id);
// 备注信息     成功向主叫发 call_answered 并向被叫其余支持通话连接发 answered_elsewhere;同一绑定连接重试幂等
//-------------------------------------------------------------------------------------------------------------------
CallStatus CallManager::accept(uint64_t uid, uint64_t session_id, const std::string& call_id) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) {
      return {false, 42201, "通话已结束"};
    }
    const auto call = it->second;
    if (uid != call->callee_uid) {
      return {false, 42201, "通话已结束"};
    }
    if (call->state == CallState::Accepted) {
      if (call->callee_session == session_id) {
        return {true, 0, ""};
      }
      return {false, 42201, "通话已在其他设备接听"};
    }
    if (!transport_.is_capable_session(uid, session_id)) {
      return {false, 42201, "当前设备不支持语音通话"};
    }
    call->callee_session = session_id;
    call->state = CallState::Accepted;
    metrics::call_accept_total.fetch_add(1, std::memory_order_relaxed);
    if (call->ring_timer) {
      call->ring_timer->cancel();
      call->ring_timer.reset();
    }
    outbound.emplace_back(call->caller_session,
                          call_answered_frame(call_id, peer_id(call->callee_uid)));
    const auto ended =
        call_ended_frame(call_id, call_end_reason_str(CallEndReason::AnsweredElsewhere));
    for (const auto other : transport_.capable_sessions(uid)) {
      if (other != session_id) {
        metrics::call_answered_elsewhere_total.fetch_add(1, std::memory_order_relaxed);
        outbound.emplace_back(other, ended);
      }
    }
  }
  deliver(outbound);
  return {true, 0, ""};
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     拒绝来电 仅 ringing 阶段的被叫支持通话连接可调用
// 参数说明     uid              被叫账号 id
//              session_id       拒绝设备连接 id
//              call_id          通话 id
// 返回参数     CallStatus       成功 ok=true;失败带业务码与中文提示
// 使用示例     CallStatus status = calls.reject(uid, session_id, call_id);
// 备注信息     成功向主叫与被叫其余支持通话连接发 call_ended(reason=rejected) 并释放双方占用
//-------------------------------------------------------------------------------------------------------------------
CallStatus CallManager::reject(uint64_t uid, uint64_t session_id, const std::string& call_id) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) {
      return {false, 42201, "通话已结束"};
    }
    const auto call = it->second;
    if (call->state != CallState::Ringing || uid != call->callee_uid) {
      return {false, 42201, "通话已结束"};
    }
    if (!transport_.is_capable_session(uid, session_id)) {
      return {false, 42201, "当前设备不支持语音通话"};
    }
    const auto ended = call_ended_frame(call_id, call_end_reason_str(CallEndReason::Rejected));
    outbound.emplace_back(call->caller_session, ended);
    for (const auto other : transport_.capable_sessions(uid)) {
      if (other != session_id) outbound.emplace_back(other, ended);
    }
    metrics::call_reject_total.fetch_add(1, std::memory_order_relaxed);
    metrics::call_ended_rejected_total.fetch_add(1, std::memory_order_relaxed);
    erase_locked(call_id);
  }
  deliver(outbound);
  return {true, 0, ""};
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     主叫取消呼叫 仅 ringing 阶段且仅发起连接可调用
// 参数说明     uid              主叫账号 id
//              session_id       发起连接 id
//              call_id          通话 id
// 返回参数     CallStatus       成功 ok=true;失败带业务码与中文提示
// 使用示例     CallStatus status = calls.cancel(uid, session_id, call_id);
// 备注信息     成功向被叫所有支持通话连接发 call_ended(reason=cancelled) 并释放双方占用
//-------------------------------------------------------------------------------------------------------------------
CallStatus CallManager::cancel(uint64_t uid, uint64_t session_id, const std::string& call_id) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) {
      return {false, 42201, "通话已结束"};
    }
    const auto call = it->second;
    if (call->state != CallState::Ringing) {
      return {false, 42201, "通话已结束"};
    }
    if (uid != call->caller_uid || session_id != call->caller_session) {
      return {false, 42201, "只能在发起设备操作"};
    }
    const auto ended = call_ended_frame(call_id, call_end_reason_str(CallEndReason::Cancelled));
    for (const auto session : transport_.capable_sessions(call->callee_uid)) {
      outbound.emplace_back(session, ended);
    }
    metrics::call_cancel_total.fetch_add(1, std::memory_order_relaxed);
    metrics::call_ended_cancelled_total.fetch_add(1, std::memory_order_relaxed);
    erase_locked(call_id);
  }
  deliver(outbound);
  return {true, 0, ""};
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     挂断已接听通话 仅两个绑定连接可调用
// 参数说明     uid              挂断方账号 id
//              session_id       挂断方连接 id
//              call_id          通话 id
// 返回参数     CallStatus       成功 ok=true;失败带业务码与中文提示
// 使用示例     CallStatus status = calls.end(uid, session_id, call_id);
// 备注信息     成功向双方绑定连接发 call_ended(reason=hangup) 并释放双方占用
//-------------------------------------------------------------------------------------------------------------------
CallStatus CallManager::end(uint64_t uid, uint64_t session_id, const std::string& call_id) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) {
      return {false, 42201, "通话已结束"};
    }
    const auto call = it->second;
    if (call->state != CallState::Accepted) {
      return {false, 42201, "通话已结束"};
    }
    const bool from_caller = uid == call->caller_uid && session_id == call->caller_session;
    const bool from_callee = uid == call->callee_uid && session_id == call->callee_session;
    if (!from_caller && !from_callee) {
      return {false, 42201, "通话已结束"};
    }
    const auto ended = call_ended_frame(call_id, call_end_reason_str(CallEndReason::Hangup));
    outbound.emplace_back(call->caller_session, ended);
    outbound.emplace_back(call->callee_session, ended);
    metrics::call_ended_hangup_total.fetch_add(1, std::memory_order_relaxed);
    erase_locked(call_id);
  }
  deliver(outbound);
  return {true, 0, ""};
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     在两个绑定连接之间透传 WebRTC 信令
// 参数说明     uid              发送方账号 id
//              session_id       发送方连接 id
//              call_id          通话 id
//              signal           不透明 JSON 对象 offer/answer/candidate
// 返回参数     void             无返回值
// 使用示例     calls.signal(uid, session_id, call_id, signal);
// 备注信息     任何校验失败或状态不符都静默丢弃 不返回错误
//-------------------------------------------------------------------------------------------------------------------
void CallManager::signal(uint64_t uid, uint64_t session_id, const std::string& call_id,
                         const nlohmann::json& signal) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) return;
    const auto call = it->second;
    if (call->state != CallState::Accepted) return;
    uint64_t target = 0;
    uint64_t target_uid = 0;
    if (uid == call->caller_uid && session_id == call->caller_session) {
      target = call->callee_session;
      target_uid = call->callee_uid;
    } else if (uid == call->callee_uid && session_id == call->callee_session) {
      target = call->caller_session;
      target_uid = call->caller_uid;
    } else {
      return;
    }
    if (!signal.is_object()) return;
    if (signal.dump().size() > signal_max_bytes_) return;
    if (target == 0 || !transport_.is_capable_session(target_uid, target)) return;
    outbound.emplace_back(target, call_signal_frame(call_id, signal));
  }
  deliver(outbound);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     接听前关系失效时中止 ringing 通话
// 参数说明     call_id          通话 id
//              callee_uid       被叫账号 id
//              callee_session   尝试接听的连接 id
//              reason           结束原因 通常传 Blocked
// 返回参数     CallStatus       成功 ok=true;已被接听或状态不符返回失败
// 使用示例     CallStatus status = calls.abort_ringing(call_id, uid, session_id, CallEndReason::Blocked);
// 备注信息     仅 ringing 且被叫与连接能力匹配时结束 并向主叫与被叫支持通话连接发 reason;已被接听返回失败
//-------------------------------------------------------------------------------------------------------------------
CallStatus CallManager::abort_ringing(const std::string& call_id, uint64_t callee_uid,
                                      uint64_t callee_session, CallEndReason reason) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) {
      return {false, 42201, "通话已结束"};
    }
    const auto call = it->second;
    if (call->state != CallState::Ringing || callee_uid != call->callee_uid ||
        !transport_.is_capable_session(callee_uid, callee_session)) {
      return {false, 42201, "通话已结束"};
    }
    const auto ended = call_ended_frame(call_id, call_end_reason_str(reason));
    outbound.emplace_back(call->caller_session, ended);
    for (const auto session : transport_.capable_sessions(callee_uid)) {
      outbound.emplace_back(session, ended);
    }
    metrics::call_ended_blocked_total.fetch_add(1, std::memory_order_relaxed);
    erase_locked(call_id);
  }
  deliver(outbound);
  return {true, 0, ""};
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     处理连接断开 按绑定关系与状态结束通话
// 参数说明     uid              断开连接的账号 id
//              session_id       断开连接的 session_id
// 返回参数     void             无返回值
// 使用示例     calls.on_disconnect(uid, session_id);
// 备注信息     调用前连接必须已从 SessionRegistry 注销;只处理绑定连接或被叫最后一个支持通话连接
//-------------------------------------------------------------------------------------------------------------------
void CallManager::on_disconnect(uint64_t uid, uint64_t session_id) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto occupied = by_uid_.find(uid);
    if (occupied == by_uid_.end()) return;
    const auto it = calls_.find(occupied->second);
    if (it == calls_.end()) {
      by_uid_.erase(occupied);
      return;
    }
    const auto call = it->second;
    if (call->state == CallState::Accepted) {
      uint64_t other = 0;
      if (uid == call->caller_uid && session_id == call->caller_session) {
        other = call->callee_session;
      } else if (uid == call->callee_uid && session_id == call->callee_session) {
        other = call->caller_session;
      } else {
        return;
      }
      outbound.emplace_back(
          other, call_ended_frame(call->call_id,
                                  call_end_reason_str(CallEndReason::PeerDisconnected)));
      metrics::call_ended_peer_disconnected_total.fetch_add(1, std::memory_order_relaxed);
      erase_locked(call->call_id);
    } else if (uid == call->caller_uid && session_id == call->caller_session) {
      const auto ended = call_ended_frame(
          call->call_id, call_end_reason_str(CallEndReason::PeerDisconnected));
      for (const auto session : transport_.capable_sessions(call->callee_uid)) {
        outbound.emplace_back(session, ended);
      }
      metrics::call_ended_peer_disconnected_total.fetch_add(1, std::memory_order_relaxed);
      erase_locked(call->call_id);
    } else if (uid == call->callee_uid) {
      if (!transport_.capable_sessions(call->callee_uid).empty()) return;
      outbound.emplace_back(
          call->caller_session,
          call_ended_frame(call->call_id,
                           call_end_reason_str(CallEndReason::PeerDisconnected)));
      metrics::call_ended_peer_disconnected_total.fetch_add(1, std::memory_order_relaxed);
      erase_locked(call->call_id);
    }
  }
  deliver(outbound);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     双方被拉黑时结束涉及两人的在途通话
// 参数说明     a                账号 a 的 uid
//              b                账号 b 的 uid
//              reason           结束原因 通常传 Blocked
// 返回参数     void             无返回值
// 使用示例     calls.end_between(owner, peer, CallEndReason::Blocked);
// 备注信息     无论谁是主叫都按当前状态通知相关连接后删除通话;无匹配通话时什么都不做
//-------------------------------------------------------------------------------------------------------------------
void CallManager::end_between(uint64_t a, uint64_t b, CallEndReason reason) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto occupied = by_uid_.find(a);
    if (occupied == by_uid_.end()) return;
    const auto it = calls_.find(occupied->second);
    if (it == calls_.end()) return;
    const auto call = it->second;
    const bool involves = (call->caller_uid == a && call->callee_uid == b) ||
                          (call->caller_uid == b && call->callee_uid == a);
    if (!involves) return;
    const auto ended = call_ended_frame(call->call_id, call_end_reason_str(reason));
    if (call->state == CallState::Accepted) {
      outbound.emplace_back(call->caller_session, ended);
      outbound.emplace_back(call->callee_session, ended);
    } else {
      outbound.emplace_back(call->caller_session, ended);
      for (const auto session : transport_.capable_sessions(call->callee_uid)) {
        outbound.emplace_back(session, ended);
      }
    }
    metrics::call_ended_blocked_total.fetch_add(1, std::memory_order_relaxed);
    erase_locked(call->call_id);
  }
  deliver(outbound);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     统计当前内存里的活跃通话数
// 参数说明     无
// 返回参数     std::size_t      活跃通话数 含 ringing 与 accepted
// 使用示例     const auto n = calls.active_count();
// 备注信息     监控与单测断言用 持锁读取
//-------------------------------------------------------------------------------------------------------------------
std::size_t CallManager::active_count() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return calls_.size();
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     查询通话中指定账号的对端 uid
// 参数说明     call_id          通话 id
//              uid              参与通话的账号 id
// 返回参数     std::optional<uint64_t> 对端 uid;通话不存在或 uid 未参与时为空
// 使用示例     auto peer = calls.peer_uid(call_id, uid);
// 备注信息     接听前回库复核配对与拉黑关系时用来取得主叫 uid 不修改任何状态
//-------------------------------------------------------------------------------------------------------------------
std::optional<uint64_t> CallManager::peer_uid(const std::string& call_id, uint64_t uid) const {
  const std::lock_guard<std::mutex> lock(mutex_);
  const auto it = calls_.find(call_id);
  if (it == calls_.end()) return std::nullopt;
  const auto& call = it->second;
  if (call->caller_uid == uid) return call->callee_uid;
  if (call->callee_uid == uid) return call->caller_uid;
  return std::nullopt;
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     删除通话并释放双方占用 调用方必须持有 mutex_
// 参数说明     call_id          通话 id
// 返回参数     void             无返回值
// 使用示例     erase_locked(call_id);
// 备注信息     取消并清空响铃定时器 仅删除仍指向该通话的 by_uid_ 条目
//-------------------------------------------------------------------------------------------------------------------
void CallManager::erase_locked(const std::string& call_id) {
  const auto it = calls_.find(call_id);
  if (it == calls_.end()) return;
  const auto call = it->second;
  if (call->ring_timer) {
    call->ring_timer->cancel();
    call->ring_timer.reset();
  }
  const auto caller = by_uid_.find(call->caller_uid);
  if (caller != by_uid_.end() && caller->second == call_id) by_uid_.erase(caller);
  const auto callee = by_uid_.find(call->callee_uid);
  if (callee != by_uid_.end() && callee->second == call_id) by_uid_.erase(callee);
  calls_.erase(it);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     解锁后逐条投递待发帧
// 参数说明     outbound         锁内收集的 (session_id, frame) 列表
// 返回参数     void             无返回值
// 使用示例     deliver(outbound);
// 备注信息     不得持锁调用 transport_.send_to_session 必须走本函数
//-------------------------------------------------------------------------------------------------------------------
void CallManager::deliver(const Pending& outbound) {
  for (const auto& entry : outbound) {
    transport_.send_to_session(entry.first, entry.second);
  }
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     响铃定时器到期处理 超时结束仍处于 ringing 的通话
// 参数说明     call_id          到期定时器对应的通话 id
// 返回参数     void             无返回值
// 使用示例     在 ring_timer 的 async_wait 回调里调用 on_ring_timeout(call_id);
// 备注信息     仅处理仍为 ringing 的通话 已接听或已结束直接忽略
//-------------------------------------------------------------------------------------------------------------------
void CallManager::on_ring_timeout(const std::string& call_id) {
  Pending outbound;
  {
    const std::lock_guard<std::mutex> lock(mutex_);
    const auto it = calls_.find(call_id);
    if (it == calls_.end()) return;
    const auto call = it->second;
    if (call->state != CallState::Ringing) return;
    const auto ended = call_ended_frame(call_id, call_end_reason_str(CallEndReason::Timeout));
    outbound.emplace_back(call->caller_session, ended);
    for (const auto session : transport_.capable_sessions(call->callee_uid)) {
      outbound.emplace_back(session, ended);
    }
    metrics::call_ended_timeout_total.fetch_add(1, std::memory_order_relaxed);
    erase_locked(call_id);
  }
  deliver(outbound);
}
