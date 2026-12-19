import 'package:flutter/widgets.dart';

/// MingCute Design 的图标子集，取自 flutter_mingcute 3.1.0（Apache-2.0）。
/// 上游 Dart 包要求 Flutter 3.47.8，项目使用 3.47.2。仅保留用到的字形和原码位。
/// 两种样式共用码位，必须按字族区分。新增时按各字族常量的码位提取字形，
/// 保留原始轮廓和水平位置。重算字形边界时，左侧留白也要随 xMin 同步调整。
abstract final class MingCuteIcons {
  static const _package = 'mingcute_icons';
  static const _line = 'MingCuteLine';
  static const _fill = 'MingCuteFill';

  static const addLine =
      IconData(0xE006, fontFamily: _line, fontPackage: _package);
  static const bookmarkLine =
      IconData(0xE0CD, fontFamily: _line, fontPackage: _package);
  static const brainLine =
      IconData(0xE0EA, fontFamily: _line, fontPackage: _package);
  static const camera2OffLine =
      IconData(0xE120, fontFamily: _line, fontPackage: _package);
  static const cellphoneLine =
      IconData(0xE13E, fontFamily: _line, fontPackage: _package);
  static const chartBarLine =
      IconData(0xE148, fontFamily: _line, fontPackage: _package);
  static const chat2Line =
      IconData(0xE155, fontFamily: _line, fontPackage: _package);
  static const checkCircleLine =
      IconData(0xE15D, fontFamily: _line, fontPackage: _package);
  static const checkLine =
      IconData(0xE15B, fontFamily: _line, fontPackage: _package);
  static const closeLine =
      IconData(0xE181, fontFamily: _line, fontPackage: _package);
  static const cloudOffLine =
      IconData(0xE846, fontFamily: _line, fontPackage: _package);
  static const computerLine =
      IconData(0xE1A4, fontFamily: _line, fontPackage: _package);
  static const contrastLine =
      IconData(0xE84F, fontFamily: _line, fontPackage: _package);
  static const delete2Line =
      IconData(0xE1F2, fontFamily: _line, fontPackage: _package);
  static const deviceLine =
      IconData(0xE1FA, fontFamily: _line, fontPackage: _package);
  static const documentLine =
      IconData(0xE214, fontFamily: _line, fontPackage: _package);
  static const downLine =
      IconData(0xE220, fontFamily: _line, fontPackage: _package);
  static const emojiLine =
      IconData(0xE258, fontFamily: _line, fontPackage: _package);
  static const exitLine =
      IconData(0xE269, fontFamily: _line, fontPackage: _package);
  static const eyeLine =
      IconData(0xE26E, fontFamily: _line, fontPackage: _package);
  static const eyeOffLine =
      IconData(0xE889, fontFamily: _line, fontPackage: _package);
  static const forbidCircleLine =
      IconData(0xE2EE, fontFamily: _line, fontPackage: _package);
  static const gridLine =
      IconData(0xE32C, fontFamily: _line, fontPackage: _package);
  static const heartLine =
      IconData(0xE354, fontFamily: _line, fontPackage: _package);
  static const imageOffLine =
      IconData(0xE90C, fontFamily: _line, fontPackage: _package);
  static const informationLine =
      IconData(0xE38D, fontFamily: _line, fontPackage: _package);
  static const layersLine =
      IconData(0xE3B3, fontFamily: _line, fontPackage: _package);
  static const leftLine =
      IconData(0xE3D1, fontFamily: _line, fontPackage: _package);
  static const lockLine =
      IconData(0xE402, fontFamily: _line, fontPackage: _package);
  static const message3Line =
      IconData(0xE434, fontFamily: _line, fontPackage: _package);
  static const micLine =
      IconData(0xE43E, fontFamily: _line, fontPackage: _package);
  static const more1Line =
      IconData(0xE462, fontFamily: _line, fontPackage: _package);
  static const notificationLine =
      IconData(0xE48A, fontFamily: _line, fontPackage: _package);
  static const notificationOffLine =
      IconData(0xE48C, fontFamily: _line, fontPackage: _package);
  static const paperLine =
      IconData(0xE4A9, fontFamily: _line, fontPackage: _package);
  static const pauseLine =
      IconData(0xE4B7, fontFamily: _line, fontPackage: _package);
  static const pic2Line =
      IconData(0xE4DB, fontFamily: _line, fontPackage: _package);
  static const picLine =
      IconData(0xE4DA, fontFamily: _line, fontPackage: _package);
  static const pinLine =
      IconData(0xE4E0, fontFamily: _line, fontPackage: _package);
  static const qrcodeLine =
      IconData(0xE50A, fontFamily: _line, fontPackage: _package);
  static const radarLine =
      IconData(0xE514, fontFamily: _line, fontPackage: _package);
  static const refresh1Line =
      IconData(0xE52C, fontFamily: _line, fontPackage: _package);
  static const refresh2Line =
      IconData(0xE52D, fontFamily: _line, fontPackage: _package);
  static const refreshAnticlockwise1Line =
      IconData(0xE531, fontFamily: _line, fontPackage: _package);
  static const rightLine =
      IconData(0xE54E, fontFamily: _line, fontPackage: _package);
  static const roundLine =
      IconData(0xE55C, fontFamily: _line, fontPackage: _package);
  static const safeShieldLine =
      IconData(0xE570, fontFamily: _line, fontPackage: _package);
  static const scanLine =
      IconData(0xE57C, fontFamily: _line, fontPackage: _package);
  static const searchLine =
      IconData(0xE58B, fontFamily: _line, fontPackage: _package);
  static const settings3Line =
      IconData(0xE5A1, fontFamily: _line, fontPackage: _package);
  static const settingsHorizontalLine =
      IconData(0xE989, fontFamily: _line, fontPackage: _package);
  static const sparklesLine =
      IconData(0xE5EC, fontFamily: _line, fontPackage: _package);
  static const thumbDownLine =
      IconData(0xE659, fontFamily: _line, fontPackage: _package);
  static const thumbUpLine =
      IconData(0xE65B, fontFamily: _line, fontPackage: _package);
  static const unlinkLine =
      IconData(0xE6AC, fontFamily: _line, fontPackage: _package);
  static const user2Line =
      IconData(0xE6B8, fontFamily: _line, fontPackage: _package);
  static const userAddLine =
      IconData(0xE6BC, fontFamily: _line, fontPackage: _package);
  static const userRemoveLine =
      IconData(0xE6C8, fontFamily: _line, fontPackage: _package);
  static const warningLine =
      IconData(0xE703, fontFamily: _line, fontPackage: _package);

  static const bookmarkFill =
      IconData(0xE0CD, fontFamily: _fill, fontPackage: _package);
  static const chat2Fill =
      IconData(0xE155, fontFamily: _fill, fontPackage: _package);
  static const checkCircleFill =
      IconData(0xE15D, fontFamily: _fill, fontPackage: _package);
  static const eyeFill =
      IconData(0xE26E, fontFamily: _fill, fontPackage: _package);
  static const heartFill =
      IconData(0xE354, fontFamily: _fill, fontPackage: _package);
  static const layersFill =
      IconData(0xE3B3, fontFamily: _fill, fontPackage: _package);
  static const micFill =
      IconData(0xE43E, fontFamily: _fill, fontPackage: _package);
  static const notificationFill =
      IconData(0xE48A, fontFamily: _fill, fontPackage: _package);
  static const pauseFill =
      IconData(0xE4B7, fontFamily: _fill, fontPackage: _package);
  static const pinFill =
      IconData(0xE4E0, fontFamily: _fill, fontPackage: _package);
  static const playFill =
      IconData(0xE4EC, fontFamily: _fill, fontPackage: _package);
  static const radarFill =
      IconData(0xE514, fontFamily: _fill, fontPackage: _package);
  static const sendPlaneFill =
      IconData(0xE59B, fontFamily: _fill, fontPackage: _package);
  static const thumbDownFill =
      IconData(0xE659, fontFamily: _fill, fontPackage: _package);
  static const thumbUpFill =
      IconData(0xE65B, fontFamily: _fill, fontPackage: _package);
  static const user2Fill =
      IconData(0xE6B8, fontFamily: _fill, fontPackage: _package);
  static const warningFill =
      IconData(0xE703, fontFamily: _fill, fontPackage: _package);
}
