"""Regenerate Duologue app icon files from assets/icon.svg.

Run with the project's pinned Python and PySide6 plus Pillow:
  uv run --no-config --isolated --no-project --python 3.13.14 \
      --with PySide6-Essentials==6.12.1 --with pillow==11.3.0 \
      python scripts/make-icons.py
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / 'assets'
ICON_SVG = ASSETS / 'icon.svg'


def render(svg, size):
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise SystemExit(f'invalid SVG: {svg}')
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return image


def main():
    QGuiApplication(sys.argv[:1])
    iconset = [
        ('icon_16x16.png', 16), ('icon_16x16@2x.png', 32),
        ('icon_32x32.png', 32), ('icon_32x32@2x.png', 64),
        ('icon_128x128.png', 128), ('icon_128x128@2x.png', 256),
        ('icon_256x256.png', 256), ('icon_256x256@2x.png', 512),
        ('icon_512x512.png', 512), ('icon_512x512@2x.png', 1024),
    ]
    with tempfile.TemporaryDirectory(prefix='duologue-icon-') as tmp:
        tmp = Path(tmp)
        icon_dir = tmp / 'icon.iconset'
        icon_dir.mkdir()
        for name, size in iconset:
            render(ICON_SVG, size).save(str(icon_dir / name))
        subprocess.run(['iconutil', '-c', 'icns', str(icon_dir), '-o', str(ASSETS / 'icon.icns')], check=True)
    render(ICON_SVG, 1024).save(str(ASSETS / 'icon-1024.png'))
    render(ICON_SVG, 512).save(str(ASSETS / 'icon.png'))
    Image.open(ASSETS / 'icon-1024.png').convert('RGBA').save(
        ASSETS / 'icon.ico', format='ICO',
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print('wrote', ', '.join(p.name for p in sorted(ASSETS.glob('icon*'))))


if __name__ == '__main__':
    main()
