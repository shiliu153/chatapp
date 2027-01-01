import 'package:chatapp_app/call/call_controller.dart';
import 'package:chatapp_app/call/call_models.dart';

/// 测试用假通话控制器(Task 11 Widget 测试共用):不驱动真实状态机/媒体,
/// 记录界面回调并允许用例直接改状态来模拟各阶段。
class FakeCallController extends CallController {
  FakeCallController(this._initial);

  CallState _initial;

  /// 回调流水,如 'accept' / 'startCall:u9' / 'hangUp' / 'dismiss'。
  final List<String> calls = [];

  /// 直接设置当前状态(模拟控制器推进到下一阶段)。
  void setState(CallState next) {
    _initial = next;
    state = next;
  }

  @override
  CallState build() => _initial;

  @override
  Future<void> startCall(String peerId) async => calls.add('startCall:$peerId');

  @override
  Future<void> accept() async => calls.add('accept');

  @override
  void reject() => calls.add('reject');

  @override
  void cancel() => calls.add('cancel');

  @override
  void hangUp() => calls.add('hangUp');

  @override
  void toggleMute() => calls.add('toggleMute');

  @override
  void toggleSpeaker() => calls.add('toggleSpeaker');

  @override
  void dismiss() => calls.add('dismiss');
}
