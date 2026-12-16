import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:phosphor_glyphs/phosphor_glyphs.dart';

import '../../core/api_exception.dart';
import '../../core/image_pick.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import 'feed_repository.dart';
import 'post_draft_store.dart';
import 'square_controller.dart';
import 'widgets/compose_photo_grid.dart';

/// 单张图片上限 5MB(与后端 `config/images.py` 一致,本地先拦一次)。
const _maxBytes = 5 * 1024 * 1024;

/// 单条动态最多几张图。
///
/// 直接引用 `pickImagesDefaultLimit`(相册多选的默认上限):两处若各写一个 9 就会漂移 ——
/// 「相册让你选 12 张、页面只收 9 张」这种不一致不会有任何测试或门禁发现。
const _maxCount = pickImagesDefaultLimit;

/// 正文上限(与后端 `posts` 序列化器的 500 字上限一致)。
const _maxTextLength = 500;

typedef _Picked = ({Uint8List bytes, String name});

/// 发布动态(附录 E / E-5.6c):§9.4 二级页 shell + 正文输入 + 三列选图 +
/// 底部主操作「发布」。
///
/// **只换皮**:正文与图片的上限、超限提示、发布成功后 `pop(true)` 与失效
/// `squareProvider` 的行为与改版前逐字一致。两处按 page spec 落地:
/// - 正文走 `EmberField`(高 52 起、`radius.md`、focus 2px `brand.default`);
/// - 提交失败给表单底部的 `status.danger` 提示条 + 保留已填内容(§5),不弹 Toast。
///
/// 自 #869 起,正文还会落到本机文字草稿(键 `post_draft:{accountId}`,只存文字):
/// - 输入防抖 300ms 落盘,离开时若还在防抖窗口内由 `dispose` 补存;
/// - 再次进入且本机有草稿时先给「继续上次编辑 / 丢弃」选择,用户选「丢弃」才清;
/// - 发布成功 / 用户明确丢弃后清草稿;清空输入也会清掉;
/// - 图片不进草稿:带图离开提示「仅保存文字，回来后需要重新选图」,纯图离开单独确认;
/// - 发布超时结果不明时给「查看我的动态」入口,不自动重发。
class PostComposePage extends ConsumerStatefulWidget {
  /// 构造发帖页。
  const PostComposePage({super.key, this.pickImages = pickImagesFromGallery});

  /// 测试注入用;默认打开系统相册多选。
  final PickImages pickImages;

  @override
  ConsumerState<PostComposePage> createState() => _PostComposePageState();
}

class _PostComposePageState extends ConsumerState<PostComposePage> {
  final _text = TextEditingController();
  final _images = <_Picked>[];
  bool _submitting = false;

  /// 提交失败的提示条文案;`null` 时不出提示条。
  String? _submitError;

  /// 提交失败是否属于「网络超时、结果不明」:是则给「查看我的动态」入口。
  bool _submitTimedOut = false;

  /// 正文草稿防抖定时器(输入 300ms 没有新字符才落盘,免得一个字一次写)。
  Timer? _draftTimer;

  /// 草稿仓库。存成字段是因为 `dispose` 里不能用 `ref`(同聊天页的取舍)。
  PostDraftStore? _drafts;

  /// 本机已有、等待用户选择「继续上次编辑 / 丢弃」的草稿。
  String? _pendingDraft;

  /// 刚选择继续上次编辑:给一条轻提示。
  bool _restored = false;

  /// 最近一次保存失败:页面必须给提示,不能静默丢弃。
  bool _saveFailed = false;

  /// 发布成功 / 明确丢弃后置真:之后 `dispose` 不再补存,避免旧草稿复活。
  bool _finished = false;

  /// 正在弹离开确认,避免连点返回弹出两个对话框。
  bool _leaving = false;

  /// 输入停止多久后把草稿落盘(与聊天页同一档)。
  static const draftDebounce = Duration(milliseconds: 300);

  @override
  void initState() {
    super.initState();
    _drafts = ref.read(postDraftStoreProvider);
    unawaited(_loadDraft());
  }

  /// 把本机当前账号的草稿读出来;有草稿时只记下来,等用户选继续或丢弃。
  Future<void> _loadDraft() async {
    await _drafts?.preload();
    if (!mounted) return;
    final draft = _drafts?.draft;
    if (draft == null || draft.trim().isEmpty) return;
    // 用户手快已经开始打字了:不拿旧草稿打扰他。
    if (_text.text.isNotEmpty) return;
    setState(() => _pendingDraft = draft);
  }

  @override
  void dispose() {
    // 还有没落盘的草稿(打完字 300ms 内就按了返回):当场补存一次,
    // 否则「手快」会白打。这里不能 await、也不该 await —— 写盘是页面生命周期
    // 之外的 I/O,用字段 [_drafts] 而不是 ref(dispose 里碰 ref 是禁止的)。
    if ((_draftTimer?.isActive ?? false) &&
        !_finished &&
        _text.text.trim().isNotEmpty) {
      unawaited(_drafts?.save(_text.text) ?? Future<bool>.value(false));
    }
    _draftTimer?.cancel();
    _text.dispose();
    super.dispose();
  }

  /// 继续上次编辑:把草稿填进输入框并把光标放末尾。
  void _resumeDraft() {
    final draft = _pendingDraft;
    if (draft == null) return;
    setState(() {
      _pendingDraft = null;
      _restored = true;
      _saveFailed = false;
      _text.value = TextEditingValue(
        text: draft,
        selection: TextSelection.collapsed(offset: draft.length),
      );
    });
  }

  /// 明确丢弃:清掉本机草稿并收起提示。
  Future<void> _discardDraft() async {
    setState(() {
      _pendingDraft = null;
      _restored = false;
    });
    final ok = await _drafts?.clear() ?? true;
    if (!mounted) return;
    if (!ok) EmberToast.show(context, '无法清除草稿');
  }

  /// 输入框内容变化:排一次草稿落盘(防抖),清空则立刻删键。
  ///
  /// Args:
  ///   text: 输入框当前内容。
  void _onTextChanged(String text) {
    final hadPending = _pendingDraft != null;
    setState(() {
      if (hadPending) _pendingDraft = null;
      _restored = false;
    });
    _draftTimer?.cancel();
    if (_finished) return;
    if (text.trim().isEmpty) {
      // 还在「继续 / 丢弃」选择期时用户只是碰了下输入框(或只敲了空格):
      // 不能越过「用户选丢弃才清」去删旧草稿。
      if (!hadPending) {
        _saveFailed = false;
        unawaited(_persistClear());
      }
      return;
    }
    _draftTimer = Timer(draftDebounce, () {
      unawaited(_persistSave(text));
    });
  }

  Future<void> _persistSave(String text) async {
    final ok = await _drafts?.save(text) ?? false;
    if (!mounted) return;
    setState(() => _saveFailed = !ok);
  }

  Future<void> _persistClear() async {
    final ok = await _drafts?.clear() ?? true;
    if (!mounted) return;
    setState(() => _saveFailed = !ok);
  }

  /// 选图:把相册选回来的文件逐个过两道护栏,再追加到 [_images]。
  ///
  /// 两道护栏的**可达性不同**(2026-11-28 实测 + 用例钉住,见 #532):
  /// - **「最多 9 张」可达**:加号格只在 `< 9` 时渲染,但「已选 2 张再一次性多选 9 张」
  ///   会让循环补到 9 张后命中本分支 —— 这是真实用户路径;
  /// - **「单张 > 5MB」生产路径够不到**:`pickImagesFromGallery` 传了
  ///   `maxWidth: 1080 / imageQuality: 85`,image_picker 在交给本页之前就降采样了。
  ///   它**保留为防御性护栏**(将来放开 `maxWidth` 时不至于裸奔),并由
  ///   `app/test/features/square/post_compose_page_test.dart` 用注入的假 picker 覆盖。
  Future<void> _pick() async {
    final files = await widget.pickImages();
    if (!mounted) return;
    if (files.isEmpty) return;
    for (final file in files) {
      if (_images.length >= _maxCount) {
        EmberToast.show(context, '最多 $_maxCount 张图片');
        break;
      }
      final bytes = await file.readAsBytes();
      if (!mounted) return;
      if (bytes.length > _maxBytes) {
        EmberToast.show(context, '单张图片不能超过 5MB');
        continue;
      }
      _images.add((bytes: bytes, name: file.name));
    }
    setState(() {});
  }

  /// 离开前的确认:带图 / 纯图 / 文字没存住各有各的说法。
  ///
  /// Returns:
  ///   可以离开返回 `true`;用户选「继续编辑」返回 `false`。
  Future<bool> _confirmLeave() async {
    final text = _text.text.trim();
    final hasImages = _images.isNotEmpty;
    if (_saveFailed && text.isNotEmpty) {
      return showEmberDialog(
        context,
        icon: PhosphorIconsRegular.warningCircle,
        title: '离开发布页?',
        message: '文字未能保存，离开后会丢失。',
        confirmLabel: '离开',
        cancelLabel: '继续编辑',
        danger: true,
        confirmKey: const Key('compose.leave.confirm'),
        cancelKey: const Key('compose.leave.cancel'),
      );
    }
    if (hasImages && text.isEmpty) {
      // 纯图片:草稿只存文字,离开就等于把图丢了 —— 单独确认。
      return showEmberDialog(
        context,
        icon: PhosphorIconsRegular.image,
        title: '丢弃已选图片?',
        message: '图片不会保存到草稿，离开后需要重新选择。',
        confirmLabel: '丢弃图片',
        cancelLabel: '继续编辑',
        danger: true,
        confirmKey: const Key('compose.leave.confirm'),
        cancelKey: const Key('compose.leave.cancel'),
      );
    }
    if (hasImages) {
      return showEmberDialog(
        context,
        icon: PhosphorIconsRegular.image,
        title: '离开发布页?',
        message: '仅保存文字，回来后需要重新选图。',
        confirmLabel: '离开',
        cancelLabel: '继续编辑',
        confirmKey: const Key('compose.leave.confirm'),
        cancelKey: const Key('compose.leave.cancel'),
      );
    }
    return true;
  }

  /// 返回键 / 系统返回的统一入口。
  Future<void> _handleBack() async {
    if (_leaving) return;
    _leaving = true;
    try {
      final ok = await _confirmLeave();
      if (!mounted) return;
      if (ok) Navigator.of(context).pop();
    } finally {
      _leaving = false;
    }
  }

  Future<void> _submit() async {
    final submittedText = _text.text.trim();
    setState(() {
      _submitError = null;
      _submitTimedOut = false;
      _submitting = true;
    });
    try {
      await ref.read(feedRepositoryProvider).createPost(
          text: submittedText, images: List.of(_images));
      // 发出去了:取消尚未触发的防抖并清掉本机草稿。clear 在仓库里排在上一次
      // 写入之后 —— 迟到的旧写入不会把已清空的草稿复活。
      _draftTimer?.cancel();
      _finished = true;
      await _drafts?.clear();
      ref.invalidate(squareProvider);
      if (mounted) Navigator.of(context).pop(true);
    } on ApiException catch (error) {
      if (!mounted) return;
      // 提交失败:提示条 + 保留正文与已选图(不弹 Toast,§5)。
      setState(() {
        _submitError = error.message;
        _submitTimedOut = error.timedOut;
      });
      // 失败后页面还在:正文若还没等到防抖落盘,立刻补存一次草稿。
      if (_text.text.trim().isNotEmpty) {
        _draftTimer?.cancel();
        unawaited(_persistSave(_text.text));
      }
    } finally {
      if (mounted) setState(() => _submitting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    final canSubmit =
        !_submitting && (_text.text.trim().isNotEmpty || _images.isNotEmpty);
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (didPop) return;
        unawaited(_handleBack());
      },
      child: EmberPageScaffold(
        title: '发布动态',
        backKey: const Key('compose.back'),
        onBack: () => unawaited(_handleBack()),
        bottomBar: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (_submitError != null) ...[
              _ComposeErrorBanner(message: _submitError!),
              if (_submitTimedOut) ...[
                SizedBox(height: tokens.space8),
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        '请求可能已送达，请先确认是否发布成功',
                        style: TextStyle(
                          fontSize: tokens.fontSizeCaption,
                          height: tokens.fontLineHeightCaption,
                          color: colors.textSecondary,
                        ),
                      ),
                    ),
                    SizedBox(width: tokens.space8),
                    EmberButton(
                      key: const Key('compose.viewMyPosts'),
                      label: '查看我的动态',
                      variant: EmberButtonVariant.text,
                      onPressed: () => context.push('/my-posts'),
                    ),
                  ],
                ),
              ],
              SizedBox(height: tokens.space12),
            ],
            EmberButton(
              key: const Key('compose.submit'),
              label: '发布',
              expand: true,
              loading: _submitting,
              onPressed: canSubmit ? _submit : null,
            ),
          ],
        ),
        body: ListView(
          // 横向 20 由 shell 给(§9.4),这里只补纵向气口。
          padding: EdgeInsets.only(top: tokens.space16, bottom: tokens.space40),
          children: [
            if (_pendingDraft != null) ...[
              _DraftPrompt(
                onResume: _submitting ? null : _resumeDraft,
                onDiscard: _submitting ? null : () => unawaited(_discardDraft()),
              ),
              SizedBox(height: tokens.space16),
            ],
            EmberField(
              fieldKey: const Key('compose.text'),
              controller: _text,
              placeholder: '分享新鲜事…',
              label: '正文',
              maxLines: 6,
              maxLength: _maxTextLength,
              onChanged: _onTextChanged,
            ),
            SizedBox(height: tokens.space4),
            // 字数计数自己画(EmberField 不渲染 Material 的计数器,§8.3 输入框只有四态)。
            Align(
              alignment: Alignment.centerRight,
              child: ExcludeSemantics(
                child: Text(
                  '${_text.text.length}/$_maxTextLength',
                  key: const Key('compose.counter'),
                  style: TextStyle(
                    fontSize: tokens.fontSizeCaption,
                    height: tokens.fontLineHeightCaption,
                    color: colors.textTertiary,
                  ),
                ),
              ),
            ),
            if (_saveFailed)
              Padding(
                padding: EdgeInsets.only(top: tokens.space4),
                child: Semantics(
                  liveRegion: true,
                  child: Text(
                    '无法保存草稿，离开后会丢失',
                    key: const Key('compose.saveFailed'),
                    style: TextStyle(
                      fontSize: tokens.fontSizeCaption,
                      height: tokens.fontLineHeightCaption,
                      color: colors.statusDanger,
                    ),
                  ),
                ),
              )
            else if (_restored)
              Padding(
                padding: EdgeInsets.only(top: tokens.space4),
                child: Text(
                  '已恢复本机文字草稿',
                  key: const Key('compose.restored'),
                  style: TextStyle(
                    fontSize: tokens.fontSizeCaption,
                    height: tokens.fontLineHeightCaption,
                    color: colors.textSecondary,
                  ),
                ),
              ),
            SizedBox(height: tokens.space16),
            ComposePhotoGrid(
              images: [for (final item in _images) item.bytes],
              onAdd: _pick,
              onRemove: (index) => setState(() => _images.removeAt(index)),
            ),
          ],
        ),
      ),
    );
  }
}

/// 再次打开发布页时的「继续上次编辑 / 丢弃」选择卡。
class _DraftPrompt extends StatelessWidget {
  const _DraftPrompt({required this.onResume, required this.onDiscard});

  final VoidCallback? onResume;
  final VoidCallback? onDiscard;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return EmberCard(
      key: const Key('compose.draft.prompt'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            '上次还有一段没发出去的文字',
            style: TextStyle(
              fontSize: tokens.fontSizeBody,
              height: tokens.fontLineHeightBody,
              fontWeight: FontWeight.w600,
              color: colors.textPrimary,
            ),
          ),
          SizedBox(height: tokens.space12),
          Row(
            children: [
              Expanded(
                child: EmberButton(
                  key: const Key('compose.draft.resume'),
                  label: '继续上次编辑',
                  onPressed: onResume,
                ),
              ),
              SizedBox(width: tokens.space12),
              Expanded(
                child: EmberButton(
                  key: const Key('compose.draft.discard'),
                  label: '丢弃',
                  variant: EmberButtonVariant.secondary,
                  onPressed: onDiscard,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// 提交失败提示条:`status.danger` 描边 + 图标 + 文案(page spec §5)。
///
/// 与编辑资料页的 `FormErrorBanner` 是同一形态的两份实现 —— 不跨 feature import
/// (与照片格删除徽标同一条口径:几十行不值得让 `square` 依赖 `profile`)。
class _ComposeErrorBanner extends StatelessWidget {
  const _ComposeErrorBanner({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    final colors = context.ember;
    return Semantics(
      liveRegion: true,
      label: '发布失败，$message',
      child: Container(
        padding: EdgeInsets.symmetric(
          horizontal: tokens.space12,
          vertical: tokens.space8,
        ),
        decoration: BoxDecoration(
          color: colors.surfaceCard,
          borderRadius: BorderRadius.circular(tokens.radiusMd),
          border: Border.all(color: colors.statusDanger),
        ),
        child: Row(
          children: [
            Icon(
              PhosphorIconsRegular.warningCircle,
              size: tokens.sizeIcon16,
              color: colors.statusDanger,
            ),
            SizedBox(width: tokens.space8),
            Expanded(
              child: Text(
                message,
                style: TextStyle(
                  fontSize: tokens.fontSizeCaption,
                  height: tokens.fontLineHeightCaption,
                  color: colors.statusDanger,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
