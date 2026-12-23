import 'package:flutter/material.dart';

/// 准入线(启动 / 登录 / 完善资料)的品牌 mark:好巧图形(透明底蓝青双气泡 + 星形)。
///
/// 2026-12-23 起(#996):图形与桌面 / 启动器图标、网页端侧栏同源 —— 复用
/// `web/src/assets/brand-mark.png` 的透明底图形(逐字节复制到
/// `app/assets/brand/brand_mark.png`,来源与规格见该目录 README)。此前这里是
/// 「朱砂圆角方 + `brand.on` 心形」:桌面图标已换成好巧图形,启动页却还是爱心,
/// 两处对不上;而网页端侧栏(#920)早已换成同一张图。
///
/// 只画图形本身,**不垫朱砂底块**:图标是透明底,直接落在 `surfacePage` 暖纸上,
/// 与 Web 侧栏一致,也不再消费 `brand.default` / `brand.on`。旧「心跳」期的渐变
/// mark(`core/widgets/app_brand_mark.dart`)继续退役,别拿回来。
///
/// **必须静态、不带任何常驻动画**:启动页 / 登录页有一批 `pumpAndSettle` 用例
/// (login_page_test / startup_flow_test / account_switch_test / kicked_offline_test /
/// agreement_gate_test),常驻无限动画会让它们永不收敛(心跳期实测坑)。
class EmberBrandMark extends StatelessWidget {
  /// 构造品牌 mark;默认 72(与 `AppBrandMark` 同尺寸,版式不变)。
  const EmberBrandMark({super.key, this.size = 72});

  /// 图片资源路径(必须与 `pubspec.yaml` 的 `assets/brand/` 登记一致)。
  static const assetPath = 'assets/brand/brand_mark.png';

  /// 边长(正方形)。
  final double size;

  @override
  Widget build(BuildContext context) {
    // 装饰图形:品牌名由下方标题念出,图标本身不再占读屏(§8.4)。
    return ExcludeSemantics(
      child: Image.asset(
        assetPath,
        width: size,
        height: size,
        fit: BoxFit.contain,
      ),
    );
  }
}
