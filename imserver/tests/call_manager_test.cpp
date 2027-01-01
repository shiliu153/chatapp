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
* 文件名称          tests/call_manager_test.cpp
* 项目名称          chat_app / imserver
* 公司名称          个人项目（shiliu153）
* 版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
* 开发环境          CMake 3.22 + g++ (C++20) Linux x86_64
* 适用平台          Linux x86_64 服务端
* 仓库地址          https://github.com/shiliu153/chatapp
*
* 修改记录
* 日期              作者               备注
* 2026-12-31        shiliu153          新增语音通话状态机单元测试
********************************************************************************************************************/
#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

#include <boost/asio/io_context.hpp>
#include <nlohmann/json.hpp>

#include "service/call_manager.h"

namespace {

using nlohmann::json;

const std::string kCall = "0123456789abcdef0123456789abcdef";
const std::string kCall2 = "fedcba9876543210fedcba9876543210";

/// 假传输层:按 uid 配置 capable_sessions,记录每条 send_to_session。
class FakeTransport : public CallTransport {
 public:
  std::unordered_map<uint64_t, std::vector<uint64_t>> by_uid;
  std::vector<std::pair<uint64_t, std::string>> sent;

  std::vector<uint64_t> capable_sessions(uint64_t uid) override {
    const auto it = by_uid.find(uid);
    if (it == by_uid.end()) return {};
    return it->second;
  }

  bool is_capable_session(uint64_t uid, uint64_t session_id) override {
    const auto it = by_uid.find(uid);
    if (it == by_uid.end()) return false;
    return std::find(it->second.begin(), it->second.end(), session_id) != it->second.end();
  }

  void send_to_session(uint64_t session_id, const std::string& frame) override {
    sent.emplace_back(session_id, frame);
  }

  /// 模拟连接已从 SessionRegistry 注销(只从能力表移除,不通知状态机)。
  void remove_session(uint64_t uid, uint64_t session_id) {
    auto it = by_uid.find(uid);
    if (it == by_uid.end()) return;
    auto& list = it->second;
    list.erase(std::remove(list.begin(), list.end(), session_id), list.end());
  }
};

json parse(const std::string& raw) { return json::parse(raw); }

std::string type_of(const std::string& raw) {
  return parse(raw).at("type").get<std::string>();
}

std::string reason_of(const std::string& raw) {
  return parse(raw).at("data").at("reason").get<std::string>();
}

/// 是否给指定 session 发过某类帧(可再限定 reason)。
bool sent_to(const FakeTransport& transport, uint64_t session, const std::string& type,
             const std::string& reason = "") {
  for (const auto& entry : transport.sent) {
    if (entry.first != session) continue;
    const auto frame = parse(entry.second);
    if (frame.value("type", "") != type) continue;
    if (!reason.empty() && frame.at("data").value("reason", "") != reason) continue;
    return true;
  }
  return false;
}

/// 取给指定 session 的某类帧;找不到时记录失败。
json frame_to(const FakeTransport& transport, uint64_t session, const std::string& type) {
  for (const auto& entry : transport.sent) {
    if (entry.first != session) continue;
    const auto frame = parse(entry.second);
    if (frame.value("type", "") == type) return frame;
  }
  ADD_FAILURE() << "没有给会话 " << session << " 发 " << type;
  return json::object();
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 邀请成功时通知被叫所有支持通话的连接并占用双方
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.InviteNotifiesAllCapableSessions
// 备注信息     覆盖 call_incoming 的 from/from_profile/ts 来自服务端 且不发给主叫
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, InviteNotifiesAllCapableSessions) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  const json profile{{"nickname", "小九"}, {"avatar", "http://cdn/avatar/u2.jpg"}};
  const auto status = calls.invite(1, 11, 2, kCall, profile);
  ASSERT_TRUE(status.ok);
  EXPECT_EQ(calls.active_count(), 1U);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_EQ(transport.sent[0].first, 21U);
  EXPECT_EQ(transport.sent[1].first, 22U);
  const auto frame = parse(transport.sent[0].second);
  EXPECT_EQ(frame.at("type"), "call_incoming");
  EXPECT_EQ(frame.at("data").at("call_id"), kCall);
  EXPECT_EQ(frame.at("data").at("from"), "u1");
  EXPECT_EQ(frame.at("data").at("from_profile"), profile);
  EXPECT_GT(frame.at("data").at("ts").get<int64_t>(), 0);
  EXPECT_EQ(transport.sent[1].second, transport.sent[0].second);
  EXPECT_FALSE(sent_to(transport, 11, "call_incoming"));
  ASSERT_TRUE(calls.peer_uid(kCall, 1).has_value());
  EXPECT_EQ(*calls.peer_uid(kCall, 1), 2U);
  ASSERT_TRUE(calls.peer_uid(kCall, 2).has_value());
  EXPECT_EQ(*calls.peer_uid(kCall, 2), 1U);
  EXPECT_FALSE(calls.peer_uid(kCall, 3).has_value());
  EXPECT_FALSE(calls.peer_uid(kCall2, 1).has_value());
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 邀请校验目标离线 自己呼叫自己 主叫或目标忙碌
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.InviteRejectsOfflineBusyAndSelf
// 备注信息     目标无 capable session 与两方占用分别给出确定的 42201 文案
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, InviteRejectsOfflineBusyAndSelf) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[3] = {31};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);

  auto status = calls.invite(1, 11, 2, kCall, json::object());
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(status.message, "对方不在线或版本不支持语音通话");
  EXPECT_EQ(calls.active_count(), 0U);

  status = calls.invite(3, 31, 3, kCall, json::object());
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(status.message, "不能呼叫自己");

  transport.by_uid[2] = {21};
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  status = calls.invite(1, 11, 3, kCall2, json::object());
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(status.message, "你正在通话中");
  status = calls.invite(3, 31, 2, kCall2, json::object());
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(status.message, "对方正在通话中");
  EXPECT_EQ(calls.active_count(), 1U);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 重复邀请幂等且 call_id 冲突被拒绝
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.DuplicateInviteIsIdempotent
// 备注信息     同发送连接同 to 同 call_id 重复邀请不重发帧 其余冲突返回 42201
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, DuplicateInviteIsIdempotentAndConflictingCallIdRejected) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21};
  transport.by_uid[3] = {31};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();

  EXPECT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  auto status = calls.invite(1, 12, 2, kCall, json::object());
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  status = calls.invite(1, 11, 3, kCall, json::object());
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_TRUE(transport.sent.empty());
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 被叫首个接听设备绑定成功 其余设备收到 answered_elsewhere
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.AcceptFirstDeviceWinsAndNotifiesOthers
// 备注信息     覆盖重复接听幂等 其它设备接听失败 以及 accepted 后重复邀请仍幂等
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, AcceptFirstDeviceWinsAndNotifiesOthers) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();

  ASSERT_TRUE(calls.accept(2, 21, kCall).ok);
  ASSERT_EQ(transport.sent.size(), 2U);
  const auto answered = frame_to(transport, 11, "call_answered");
  EXPECT_EQ(answered.at("data").at("call_id"), kCall);
  EXPECT_EQ(answered.at("data").at("peer"), "u2");
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "answered_elsewhere"));
  EXPECT_FALSE(sent_to(transport, 21, "call_ended", "answered_elsewhere"));
  EXPECT_EQ(calls.active_count(), 1U);

  transport.sent.clear();
  EXPECT_TRUE(calls.accept(2, 21, kCall).ok);
  EXPECT_TRUE(transport.sent.empty());

  auto status = calls.accept(2, 22, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(status.message, "通话已在其他设备接听");
  status = calls.accept(1, 11, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  EXPECT_TRUE(transport.sent.empty());
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 接听校验未知通话 不支持的设备与错误账号
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.AcceptRejectsUnknownIncapableAndWrongUser
// 备注信息     未知 call_id 与非法设备均返回 42201 且不改变通话状态
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, AcceptRejectsUnknownIncapableAndWrongUser) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  auto status = calls.accept(2, 21, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(status.message, "通话已结束");

  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  status = calls.accept(2, 99, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  status = calls.accept(3, 31, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_EQ(calls.active_count(), 1U);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_TRUE(calls.accept(2, 21, kCall).ok);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 拒绝来电通知主叫与被叫其余设备
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.RejectNotifiesCallerAndOtherCalleeDevices
// 备注信息     覆盖非被叫 不支持设备拒绝失败 以及成功后的占用释放
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, RejectNotifiesCallerAndOtherCalleeDevices) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();

  auto status = calls.reject(2, 99, kCall);
  EXPECT_FALSE(status.ok);
  status = calls.reject(1, 11, kCall);
  EXPECT_FALSE(status.ok);
  status = calls.reject(3, 31, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  ASSERT_TRUE(calls.reject(2, 21, kCall).ok);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "rejected"));
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "rejected"));
  EXPECT_FALSE(sent_to(transport, 21, "call_ended", "rejected"));
  EXPECT_EQ(calls.active_count(), 0U);
  status = calls.reject(2, 21, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.message, "通话已结束");
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 取消仅限主叫发起连接
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.CancelOnlyFromOriginatingCallerSession
// 备注信息     其它主叫会话与被叫取消都失败 成功后通知被叫所有支持通话连接
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, CancelOnlyFromOriginatingCallerSession) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();

  auto status = calls.cancel(1, 12, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.message, "只能在发起设备操作");
  status = calls.cancel(2, 21, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.message, "只能在发起设备操作");
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  ASSERT_TRUE(calls.cancel(1, 11, kCall).ok);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "cancelled"));
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "cancelled"));
  EXPECT_EQ(calls.active_count(), 0U);
  status = calls.cancel(1, 11, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.message, "通话已结束");
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 挂断仅接受 accepted 阶段的两个绑定连接
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.EndOnlyFromBoundConnectionsInAcceptedState
// 备注信息     覆盖 ringing 不能 end 非绑定连接失败 主叫与被叫双方都能挂断
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, EndOnlyFromBoundConnectionsInAcceptedState) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  auto status = calls.end(1, 11, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.message, "通话已结束");
  ASSERT_TRUE(calls.accept(2, 21, kCall).ok);
  transport.sent.clear();

  status = calls.end(1, 12, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.message, "通话已结束");
  status = calls.end(2, 22, kCall);
  EXPECT_FALSE(status.ok);
  status = calls.end(3, 31, kCall);
  EXPECT_FALSE(status.ok);
  status = calls.cancel(1, 11, kCall);
  EXPECT_FALSE(status.ok);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  ASSERT_TRUE(calls.end(1, 11, kCall).ok);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "hangup"));
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "hangup"));
  EXPECT_EQ(calls.active_count(), 0U);

  transport.sent.clear();
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall2, json::object()).ok);
  ASSERT_TRUE(calls.accept(2, 21, kCall2).ok);
  transport.sent.clear();
  ASSERT_TRUE(calls.end(2, 21, kCall2).ok);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "hangup"));
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "hangup"));
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 响铃超时结束 ringing 且已接听不设服务端计时器
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.RingTimeoutEndsRingingAndAcceptedNotTimedOut
// 备注信息     ring_timeout 仅用于 ringing 通知主叫与被叫所有支持通话连接 timeout
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, RingTimeoutEndsRingingAndAcceptedNotTimedOut) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::milliseconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  io.run();
  ASSERT_EQ(transport.sent.size(), 3U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "timeout"));
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "timeout"));
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "timeout"));
  EXPECT_EQ(calls.active_count(), 0U);

  io.restart();
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall2, json::object()).ok);
  ASSERT_TRUE(calls.accept(2, 21, kCall2).ok);
  transport.sent.clear();
  io.run();
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 信令只在绑定连接间转发并校验对象与大小
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.SignalOnlyBetweenBoundConnections
// 备注信息     覆盖 ringing 丢弃 非绑定丢弃 非对象丢弃 超限丢弃 对端绑定不存在丢弃
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, SignalOnlyBetweenBoundConnectionsAndValidatesPayload) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[1] = {11};
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 64);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  calls.signal(1, 11, kCall, json{{"kind", "offer"}});
  EXPECT_TRUE(transport.sent.empty());

  ASSERT_TRUE(calls.accept(2, 21, kCall).ok);
  transport.sent.clear();
  const json offer{{"kind", "offer"}, {"sdp", "v=0..."}};
  calls.signal(1, 11, kCall, offer);
  ASSERT_EQ(transport.sent.size(), 1U);
  EXPECT_EQ(transport.sent[0].first, 21U);
  const auto frame = parse(transport.sent[0].second);
  EXPECT_EQ(frame.at("type"), "call_signal");
  EXPECT_EQ(frame.at("data").at("call_id"), kCall);
  EXPECT_EQ(frame.at("data").at("signal"), offer);

  transport.sent.clear();
  calls.signal(2, 21, kCall, json{{"kind", "answer"}, {"sdp", "v=0..."}});
  ASSERT_EQ(transport.sent.size(), 1U);
  EXPECT_EQ(transport.sent[0].first, 11U);

  transport.sent.clear();
  calls.signal(1, 12, kCall, offer);
  calls.signal(2, 22, kCall, offer);
  calls.signal(3, 31, kCall, offer);
  EXPECT_TRUE(transport.sent.empty());
  calls.signal(1, 11, kCall, json::array({1, 2}));
  calls.signal(1, 11, kCall, json("text"));
  EXPECT_TRUE(transport.sent.empty());
  const json big{{"sdp", std::string(200, 'a')}};
  calls.signal(1, 11, kCall, big);
  EXPECT_TRUE(transport.sent.empty());
  transport.remove_session(2, 21);
  calls.signal(1, 11, kCall, offer);
  EXPECT_TRUE(transport.sent.empty());
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 accepted 绑定连接断开通知对端 非绑定断开无影响
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.DisconnectBoundConnection
// 备注信息     主叫或被叫绑定连接断开都向另一绑定连接发 peer_disconnected 并释放通话
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, DisconnectBoundConnectionNotifiesPeerAndEndsCall) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  ASSERT_TRUE(calls.accept(2, 21, kCall).ok);
  transport.sent.clear();
  calls.on_disconnect(1, 12);
  calls.on_disconnect(2, 22);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  transport.remove_session(1, 11);
  calls.on_disconnect(1, 11);
  ASSERT_EQ(transport.sent.size(), 1U);
  EXPECT_EQ(transport.sent[0].first, 21U);
  EXPECT_EQ(reason_of(transport.sent[0].second), "peer_disconnected");
  EXPECT_EQ(calls.active_count(), 0U);

  transport.sent.clear();
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall2, json::object()).ok);
  ASSERT_TRUE(calls.accept(2, 21, kCall2).ok);
  transport.sent.clear();
  transport.remove_session(2, 21);
  calls.on_disconnect(2, 21);
  ASSERT_EQ(transport.sent.size(), 1U);
  EXPECT_EQ(transport.sent[0].first, 11U);
  EXPECT_EQ(reason_of(transport.sent[0].second), "peer_disconnected");
  EXPECT_EQ(calls.active_count(), 0U);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 ringing 阶段断开主叫发起连接或被叫最后一个支持通话连接才结束
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.DisconnectDuringRing
// 备注信息     非发起主叫或仍有其它被叫支持通话连接时不结束 被叫无可用连接才通知主叫
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, DisconnectDuringRing) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[1] = {11, 12};
  transport.by_uid[2] = {21, 22};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  calls.on_disconnect(1, 12);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  transport.remove_session(2, 21);
  calls.on_disconnect(2, 21);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);

  transport.remove_session(2, 22);
  calls.on_disconnect(2, 22);
  ASSERT_EQ(transport.sent.size(), 1U);
  EXPECT_EQ(transport.sent[0].first, 11U);
  EXPECT_EQ(sent_to(transport, 11, "call_ended", "peer_disconnected"), true);
  EXPECT_EQ(calls.active_count(), 0U);

  transport.by_uid[2] = {21, 22};
  transport.sent.clear();
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall2, json::object()).ok);
  transport.sent.clear();
  transport.remove_session(1, 11);
  calls.on_disconnect(1, 11);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "peer_disconnected"));
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "peer_disconnected"));
  EXPECT_EQ(calls.active_count(), 0U);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 拉黑中断覆盖 ringing 与 accepted 两种状态
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.EndBetweenCoversRingingAndAccepted
// 备注信息     无论谁是主叫都按当前状态通知相关连接 reason=blocked 无关账号不误伤
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, EndBetweenCoversRingingAndAccepted) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[1] = {11, 12};
  transport.by_uid[2] = {21, 22};
  transport.by_uid[3] = {31};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  calls.end_between(1, 2, CallEndReason::Blocked);
  ASSERT_EQ(transport.sent.size(), 3U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "blocked"));
  EXPECT_EQ(calls.active_count(), 0U);

  ASSERT_TRUE(calls.invite(3, 31, 1, kCall2, json::object()).ok);
  transport.sent.clear();
  calls.end_between(1, 3, CallEndReason::Blocked);
  ASSERT_EQ(transport.sent.size(), 3U);
  EXPECT_TRUE(sent_to(transport, 31, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 12, "call_ended", "blocked"));
  EXPECT_EQ(calls.active_count(), 0U);

  transport.sent.clear();
  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  calls.end_between(1, 3, CallEndReason::Blocked);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);
  ASSERT_TRUE(calls.accept(2, 21, kCall).ok);
  transport.sent.clear();
  calls.end_between(2, 1, CallEndReason::Blocked);
  ASSERT_EQ(transport.sent.size(), 2U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "blocked"));
  EXPECT_EQ(calls.active_count(), 0U);
}

//-------------------------------------------------------------------------------------------------------------------
// 函数简介     用例 abort_ringing 仅 ringing 且被叫匹配时成功
// 参数说明     无
// 返回参数     void             无返回值
// 使用示例     ctest -R CallManagerTest.AbortRingingEndsOnlyWhileRinging
// 备注信息     覆盖未知通话 错误被叫 错误设备失败 成功通知主叫与被叫支持通话连接 已被接听返回失败
//-------------------------------------------------------------------------------------------------------------------
TEST(CallManagerTest, AbortRingingEndsOnlyWhileRingingAndCalleeMatches) {
  boost::asio::io_context io;
  FakeTransport transport;
  transport.by_uid[2] = {21, 22};
  transport.by_uid[3] = {31};
  CallManager calls(io, transport, std::chrono::seconds(30), 16384);
  auto status = calls.abort_ringing(kCall, 2, 21, CallEndReason::Blocked);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);

  ASSERT_TRUE(calls.invite(1, 11, 2, kCall, json::object()).ok);
  transport.sent.clear();
  status = calls.abort_ringing(kCall, 3, 31, CallEndReason::Blocked);
  EXPECT_FALSE(status.ok);
  status = calls.abort_ringing(kCall, 2, 99, CallEndReason::Blocked);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(calls.active_count(), 1U);
  EXPECT_TRUE(transport.sent.empty());

  ASSERT_TRUE(calls.abort_ringing(kCall, 2, 21, CallEndReason::Blocked).ok);
  ASSERT_EQ(transport.sent.size(), 3U);
  EXPECT_TRUE(sent_to(transport, 11, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 21, "call_ended", "blocked"));
  EXPECT_TRUE(sent_to(transport, 22, "call_ended", "blocked"));
  EXPECT_EQ(calls.active_count(), 0U);

  ASSERT_TRUE(calls.invite(1, 11, 2, kCall2, json::object()).ok);
  ASSERT_TRUE(calls.accept(2, 21, kCall2).ok);
  transport.sent.clear();
  status = calls.abort_ringing(kCall2, 2, 21, CallEndReason::Blocked);
  EXPECT_FALSE(status.ok);
  EXPECT_EQ(status.code, 42201);
  EXPECT_TRUE(transport.sent.empty());
  EXPECT_EQ(calls.active_count(), 1U);
}

}  // namespace
