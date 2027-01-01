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
* 文件名称          src/service/call_manager.h
* 项目名称          chat_app / imserver
* 公司名称          个人项目（shiliu153）
* 版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
* 开发环境          CMake 3.22 + g++ (C++20) Linux x86_64
* 适用平台          Linux x86_64 服务端
* 仓库地址          https://github.com/shiliu153/chatapp
*
* 修改记录
* 日期              作者               备注
* 2026-12-31        shiliu153          新增语音通话内存状态机 CallManager
********************************************************************************************************************/
#pragma once
#include <boost/asio/io_context.hpp>
#include <boost/asio/steady_timer.hpp>
#include <nlohmann/json.hpp>

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

#include "service/call_transport.h"

/// 通话结束原因(与 call_ended.reason 的七个契约值一一对应)。
enum class CallEndReason {
  Hangup,
  Rejected,
  Cancelled,
  Timeout,
  PeerDisconnected,
  Blocked,
  AnsweredElsewhere,
};

/// 通话控制操作结果:成功 ok=true;失败带业务码与中文提示。
struct CallStatus {
  bool ok;
  int code;
  std::string message;
};

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     把 CallEndReason 转成契约里的 reason 字符串
// 参数说明     reason           结束原因枚举
// 返回参数     std::string      七个合法 reason 字符串之一
// 使用示例     call_end_reason_str(CallEndReason::Hangup);
// 备注信息     与 App/Web/fixture 是同一份跨栈契约 不得自造字符串
//-------------------------------------------------------------------------------------------------------------------
std::string call_end_reason_str(CallEndReason reason);

/// 1 对 1 语音通话内存状态机(2026-12-31 语音通话)。
///
/// 只保存在 imserver 进程内,不落库、不写消息;所有迁移在互斥锁内完成,
/// 锁内只收集待发帧,解锁后通过 CallTransport 发送。调用方不得持有
/// SessionRegistry 锁再调 CallManager(on_close 必须先 unregister 再调 on_disconnect)。
class CallManager {
 public:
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
  CallManager(boost::asio::io_context& io, CallTransport& transport,
              std::chrono::milliseconds ring_timeout, std::size_t signal_max_bytes);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     析构通话状态机并取消所有响铃定时器
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     CallManager 在 io_context 停止后析构
// 备注信息     取消定时器并清空内存态 不向客户端发帧
//-------------------------------------------------------------------------------------------------------------------
  ~CallManager();

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     发起通话 登记 ringing 并向被叫所有支持通话连接发 call_incoming
// 参数说明     caller_uid       主叫账号 id
// 返回参数                  caller_session   主叫发起连接 id
// 使用示例                  callee_uid       被叫账号 id
// 备注信息                  call_id          32 位小写十六进制通话 id
//-------------------------------------------------------------------------------------------------------------------
  CallStatus invite(uint64_t caller_uid, uint64_t caller_session, uint64_t callee_uid,
                    const std::string& call_id, const nlohmann::json& from_profile);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     接听来电 第一个成功者绑定 callee_session 并通知主叫
// 参数说明     uid              接听者账号 id 必须是被叫
// 返回参数                  session_id       接听设备连接 id
// 使用示例                  call_id          通话 id
// 备注信息     CallStatus status = calls.accept(uid, session_id, call_id);
//-------------------------------------------------------------------------------------------------------------------
  CallStatus accept(uint64_t uid, uint64_t session_id, const std::string& call_id);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     拒绝来电 仅 ringing 阶段的被叫支持通话连接可调用
// 参数说明     uid              被叫账号 id
// 返回参数                  session_id       拒绝设备连接 id
// 使用示例                  call_id          通话 id
// 备注信息     CallStatus status = calls.reject(uid, session_id, call_id);
//-------------------------------------------------------------------------------------------------------------------
  CallStatus reject(uint64_t uid, uint64_t session_id, const std::string& call_id);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     主叫取消呼叫 仅 ringing 阶段且仅发起连接可调用
// 参数说明     uid              主叫账号 id
// 返回参数                  session_id       发起连接 id
// 使用示例                  call_id          通话 id
// 备注信息     CallStatus status = calls.cancel(uid, session_id, call_id);
//-------------------------------------------------------------------------------------------------------------------
  CallStatus cancel(uint64_t uid, uint64_t session_id, const std::string& call_id);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     挂断已接听通话 仅两个绑定连接可调用
// 参数说明     uid              挂断方账号 id
// 返回参数                  session_id       挂断方连接 id
// 使用示例                  call_id          通话 id
// 备注信息     CallStatus status = calls.end(uid, session_id, call_id);
//-------------------------------------------------------------------------------------------------------------------
  CallStatus end(uint64_t uid, uint64_t session_id, const std::string& call_id);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     在两个绑定连接之间透传 WebRTC 信令
// 参数说明     uid              发送方账号 id
// 返回参数                  session_id       发送方连接 id
// 使用示例                  call_id          通话 id
// 备注信息                  signal           不透明 JSON 对象 offer/answer/candidate
//-------------------------------------------------------------------------------------------------------------------
  void signal(uint64_t uid, uint64_t session_id, const std::string& call_id,
              const nlohmann::json& signal);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     接听前关系失效时中止 ringing 通话
// 参数说明     call_id          通话 id
// 返回参数                  callee_uid       被叫账号 id
// 使用示例                  callee_session   尝试接听的连接 id
// 备注信息                  reason           结束原因 通常传 Blocked
//-------------------------------------------------------------------------------------------------------------------
  CallStatus abort_ringing(const std::string& call_id, uint64_t callee_uid,
                           uint64_t callee_session, CallEndReason reason);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     处理连接断开 按绑定关系与状态结束通话
// 参数说明     uid              断开连接的账号 id
// 返回参数                  session_id       断开连接的 session_id
// 使用示例     calls.on_disconnect(uid, session_id);
// 备注信息     调用前连接必须已从 SessionRegistry 注销;只处理绑定连接或被叫最后一个支持通话连接
//-------------------------------------------------------------------------------------------------------------------
  void on_disconnect(uint64_t uid, uint64_t session_id);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     双方被拉黑时结束涉及两人的在途通话
// 参数说明     a                账号 a 的 uid
// 返回参数                  b                账号 b 的 uid
// 使用示例                  reason           结束原因 通常传 Blocked
// 备注信息     calls.end_between(owner, peer, CallEndReason::Blocked);
//-------------------------------------------------------------------------------------------------------------------
  void end_between(uint64_t a, uint64_t b, CallEndReason reason);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     统计当前内存里的活跃通话数
// 参数说明     无
// 返回参数     std::size_t      活跃通话数 含 ringing 与 accepted
// 使用示例     const auto n = calls.active_count();
// 备注信息     监控与单测断言用 持锁读取
//-------------------------------------------------------------------------------------------------------------------
std::size_t active_count() const;

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     查询通话中指定账号的对端 uid
// 参数说明     call_id          通话 id
//              uid              参与通话的账号 id
// 返回参数     std::optional<uint64_t> 对端 uid;通话不存在或 uid 未参与时为空
// 使用示例     auto peer = calls.peer_uid(call_id, uid);
// 备注信息     接听前回库复核配对与拉黑关系时用来取得主叫 uid 不修改任何状态
//-------------------------------------------------------------------------------------------------------------------
  std::optional<uint64_t> peer_uid(const std::string& call_id, uint64_t uid) const;

 private:
  enum class CallState { Ringing, Accepted };
  struct Call {
    std::string call_id;
    uint64_t caller_uid = 0;
    uint64_t callee_uid = 0;
    uint64_t caller_session = 0;
    uint64_t callee_session = 0;
    CallState state = CallState::Ringing;
    std::shared_ptr<boost::asio::steady_timer> ring_timer;
  };
  using Pending = std::vector<std::pair<uint64_t, std::string>>;

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     删除通话并释放双方占用 调用方必须持有 mutex_
// 参数说明     call_id          通话 id
// 返回参数     void             无返回值
// 使用示例     erase_locked(call_id);
// 备注信息     取消并清空响铃定时器 仅删除仍指向该通话的 by_uid_ 条目
//-------------------------------------------------------------------------------------------------------------------
  void erase_locked(const std::string& call_id);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     解锁后逐条投递待发帧
// 参数说明     outbound         锁内收集的 (session_id, frame) 列表
// 返回参数     void             无返回值
// 使用示例     deliver(outbound);
// 备注信息     不得持锁调用 transport_.send_to_session 必须走本函数
//-------------------------------------------------------------------------------------------------------------------
  void deliver(const Pending& outbound);

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     响铃定时器到期处理 超时结束仍处于 ringing 的通话
// 参数说明     call_id          到期定时器对应的通话 id
// 返回参数     void             无返回值
// 使用示例     在 ring_timer 的 async_wait 回调里调用 on_ring_timeout(call_id);
// 备注信息     仅处理仍为 ringing 的通话 已接听或已结束直接忽略
//-------------------------------------------------------------------------------------------------------------------
  void on_ring_timeout(const std::string& call_id);

  boost::asio::io_context& io_;
  CallTransport& transport_;
  std::chrono::milliseconds ring_timeout_;
  std::size_t signal_max_bytes_;
  mutable std::mutex mutex_;
  std::unordered_map<std::string, std::shared_ptr<Call>> calls_;
  std::unordered_map<uint64_t, std::string> by_uid_;
};
