import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker_platform_interface/image_picker_platform_interface.dart';

import 'package:chatapp_app/core/image_pick.dart';

/// `core/image_pick.dart` 之前一行都没跑过:平台实现换成假 `ImagePickerPlatform`,
/// 把「三个入口各传了什么参数」钉死 —— 压缩参数是最容易被顺手改掉又没人发现的东西。
class _FakePickerPlatform extends ImagePickerPlatform {
  ImageSource? source;
  ImagePickerOptions? singleOptions;
  MultiImagePickerOptions? multiOptions;

  XFile? singleResult;
  List<XFile> multiResult = const [];

  @override
  Future<XFile?> getImageFromSource({
    required ImageSource source,
    ImagePickerOptions options = const ImagePickerOptions(),
  }) async {
    this.source = source;
    singleOptions = options;
    return singleResult;
  }

  @override
  Future<List<XFile>> getMultiImageWithOptions({
    MultiImagePickerOptions options = const MultiImagePickerOptions(),
  }) async {
    multiOptions = options;
    return multiResult;
  }
}

void main() {
  late ImagePickerPlatform original;
  late _FakePickerPlatform platform;

  setUp(() {
    original = ImagePickerPlatform.instance;
    platform = _FakePickerPlatform();
    ImagePickerPlatform.instance = platform;
  });

  tearDown(() {
    ImagePickerPlatform.instance = original;
  });

  test('pickImageFromGallery:相册 + 1080 宽 + 质量 85', () async {
    platform.singleResult = XFile('/tmp/a.jpg');

    final file = await pickImageFromGallery();

    expect(file?.path, '/tmp/a.jpg');
    expect(platform.source, ImageSource.gallery);
    expect(platform.singleOptions?.maxWidth, 1080);
    expect(platform.singleOptions?.maxHeight, isNull);
    expect(platform.singleOptions?.imageQuality, 85);
  });

  test('pickImageFromGallery:用户取消 → 返回 null', () async {
    platform.singleResult = null;

    expect(await pickImageFromGallery(), isNull);
  });

  test('pickImagesFromGallery:默认上限 9 张,同一套 1080/85 压缩', () async {
    platform.multiResult = [XFile('/tmp/1.jpg'), XFile('/tmp/2.jpg')];

    final files = await pickImagesFromGallery();

    expect(files.map((file) => file.path), ['/tmp/1.jpg', '/tmp/2.jpg']);
    expect(platform.multiOptions?.limit, pickImagesDefaultLimit);
    expect(platform.multiOptions?.limit, 9);
    expect(platform.multiOptions?.imageOptions.maxWidth, 1080);
    expect(platform.multiOptions?.imageOptions.imageQuality, 85);
  });

  test('pickImagesFromGallery:自定义上限透传', () async {
    platform.multiResult = const [];

    final files = await pickImagesFromGallery(limit: 3);

    expect(files, isEmpty);
    expect(platform.multiOptions?.limit, 3);
  });

  test('pickChatImageFromGallery:长边 1920 + 质量 80(比资料照大一档)', () async {
    platform.singleResult = XFile('/tmp/chat.jpg');

    final file = await pickChatImageFromGallery();

    expect(file?.path, '/tmp/chat.jpg');
    expect(platform.source, ImageSource.gallery);
    expect(platform.singleOptions?.maxWidth, chatImageMaxSide.toDouble());
    expect(platform.singleOptions?.maxHeight, chatImageMaxSide.toDouble());
    expect(platform.singleOptions?.imageQuality, chatImageQuality);
    expect(chatImageMaxSide, 1920);
    expect(chatImageQuality, 80);
  });
}
