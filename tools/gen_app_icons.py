"""把一张正方形源图切成 App 各端所需的全部图标尺寸。

用法::

    python tools/gen_app_icons.py path/to/icon_1024.png

覆盖:Android 五档 mipmap、iOS AppIcon.appiconset(读 `Contents.json` 的尺寸表)、
macOS AppIcon.appiconset、Flutter Web 的 `app/web` 图标与 favicon、Windows 的
`app_icon.ico`。**不碰** Flutter 默认的 LaunchImage(启动图不是图标)。

源图要求:正方形、建议不小于 1024×1024。透明背景的源图会按 `--background`
给出的底色压平后再写入需要不透明底色的 PNG(iOS 的 App Store 图标不允许带 alpha)。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Iterable

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = REPO_ROOT / "app"

#: Android 各 mipmap 档位的边长(px)。
ANDROID_SIZES = {
    "mipmap-mdpi": 48,
    "mipmap-hdpi": 72,
    "mipmap-xhdpi": 96,
    "mipmap-xxhdpi": 144,
    "mipmap-xxxhdpi": 192,
}

#: macOS `AppIcon.appiconset` 的文件名 → 边长(px)。
MACOS_ICONS = {
    "app_icon_16.png": 16,
    "app_icon_32.png": 32,
    "app_icon_64.png": 64,
    "app_icon_128.png": 128,
    "app_icon_256.png": 256,
    "app_icon_512.png": 512,
    "app_icon_1024.png": 1024,
}

#: Flutter Web 的图标文件名 → 边长(px)。
WEB_ICONS = {
    "Icon-192.png": 192,
    "Icon-512.png": 512,
    "Icon-maskable-192.png": 192,
    "Icon-maskable-512.png": 512,
    "favicon.png": 16,
}

#: Windows `.ico` 里要包含的各档边长(px)。
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]


def _flatten(image: Image.Image, background: tuple[int, int, int]) -> Image.Image:
    """把带 alpha 的图按给定底色压平成 RGB。

    参数说明:
        image: 已转成 ``RGBA`` 的源图。
        background: ``(r, g, b)`` 底色元组。

    返回:
        不含 alpha 通道的 ``RGB`` 图。
    """
    canvas = Image.new("RGB", image.size, background)
    canvas.paste(image, mask=image.getchannel("A"))
    return canvas


def _render(source: Image.Image, size: int, *, opaque: bool, background: tuple[int, int, int]) -> Image.Image:
    """把源图缩放到指定边长。

    参数说明:
        source: 源图(``RGBA``)。
        size: 目标边长(px)。
        opaque: 是否压平成无 alpha 的 ``RGB``(iOS 图标要求)。
        background: 压平时使用的底色。

    返回:
        缩放后的 PIL 图像。
    """
    resized = source.resize((size, size), Image.Resampling.LANCZOS)
    if opaque:
        return _flatten(resized, background)
    return resized


def _save_png(image: Image.Image, path: Path) -> None:
    """写出一张 PNG,并打印其路径与尺寸。

    参数说明:
        image: 要写出的图像。
        path: 输出路径。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG", optimize=True)
    print(f"  {path.relative_to(REPO_ROOT).as_posix()}  {image.size[0]}x{image.size[1]}")


def _ios_targets() -> Iterable[tuple[Path, int]]:
    """从 iOS 的 ``Contents.json`` 读出每个图标文件对应的像素边长。

    返回:
        ``(输出路径, 边长)`` 的迭代器。
    """
    appiconset = APP_ROOT / "ios/Runner/Assets.xcassets/AppIcon.appiconset"
    contents = json.loads((appiconset / "Contents.json").read_text(encoding="utf-8"))
    for item in contents.get("images", []):
        filename = item.get("filename")
        if not filename:
            continue
        points = float(item["size"].split("x")[0])
        scale = float(item["scale"].rstrip("x"))
        yield appiconset / filename, round(points * scale)


def generate(source_path: Path, background: tuple[int, int, int]) -> None:
    """按各端清单生成全部图标。

    参数说明:
        source_path: 源图路径(必须为正方形 PNG)。
        background: 透明底压平使用的底色。
    """
    source = Image.open(source_path).convert("RGBA")
    if source.width != source.height:
        raise SystemExit(f"源图必须是正方形,当前 {source.width}x{source.height}")

    print("Android:")
    for folder, size in ANDROID_SIZES.items():
        target = APP_ROOT / f"android/app/src/main/res/{folder}/ic_launcher.png"
        # Android 自适应图标会自己裁切,保留 alpha 即可。
        _save_png(_render(source, size, opaque=False, background=background), target)

    print("iOS:")
    for target, size in _ios_targets():
        _save_png(_render(source, size, opaque=True, background=background), target)

    print("macOS:")
    macos_dir = APP_ROOT / "macos/Runner/Assets.xcassets/AppIcon.appiconset"
    for name, size in MACOS_ICONS.items():
        _save_png(_render(source, size, opaque=False, background=background), macos_dir / name)

    print("Flutter Web:")
    web_dir = APP_ROOT / "web"
    for name, size in WEB_ICONS.items():
        target = web_dir / ("icons/" + name if name != "favicon.png" else name)
        opaque = not name.startswith("Icon-maskable") and name != "favicon.png"
        _save_png(_render(source, size, opaque=opaque, background=background), target)

    print("Windows:")
    ico_path = APP_ROOT / "windows/runner/resources/app_icon.ico"
    largest = _render(source, 256, opaque=False, background=background)
    largest.save(ico_path, format="ICO", sizes=[(s, s) for s in ICO_SIZES])
    print(f"  {ico_path.relative_to(REPO_ROOT).as_posix()}  ICO {ICO_SIZES}")


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    参数说明:
        argv: 命令行参数(默认取 ``sys.argv[1:]``)。

    返回:
        进程退出码。
    """
    parser = argparse.ArgumentParser(description="生成 App 各端图标(输入一张正方形 PNG)")
    parser.add_argument("source", type=Path, help="源图路径,建议 1024×1024")
    parser.add_argument(
        "--background",
        default="#FFFFFF",
        help="透明底压平底色(hex,默认 #FFFFFF);iOS 图标不允许 alpha",
    )
    args = parser.parse_args(argv)
    hex_color = args.background.lstrip("#")
    if len(hex_color) != 6:
        parser.error("--background 必须是 6 位 hex,例如 #FFFFFF")
    background = tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    generate(args.source, background)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
