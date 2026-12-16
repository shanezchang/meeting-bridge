# Native builds: Windows x64 folder or macOS arm64 app, with no runtime extraction.
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_delvewheel_libs_directory
from duologue import __version__ as version

root = Path(SPECPATH).parent
mac = sys.platform == 'darwin'
if mac:
    datas = []
    binaries = [(str(root / 'build' / 'macos' / 'libDuologue.dylib'), '.')]
else:
    datas, binaries = collect_delvewheel_libs_directory('opencc')
datas.append((str(root / 'assets' / 'icon.png'), 'assets'))
for name in ('result.json', 'zh-to-en.wav', 'en-source.wav'):
    datas.append((str(root / 'src' / 'duologue' / 'samples' / name), 'samples'))

# CredRead constructs a LastWritten timestamp using an import inside win32cred.pyd.
excluded = ['numpy', 'tkinter', 'unittest']
excluded += (['duologue.audio', 'sounddevice', 'win32crypt', 'win32cred', 'win32event', 'win32api',
              'win32gui', 'winerror', 'pywintypes'] if mac else ['duologue.mac_audio', 'duologue.mac_native'])
a = Analysis([str(root / 'src' / 'duologue' / 'main.py')], datas=datas, binaries=binaries,
             hiddenimports=[] if mac else ['win32timezone'], excludes=excluded)

# The upstream hooks collect all conversion pairs and all OS/CPU variants.
t2s = {'t2s.json', 'CJK_Compatibility_Ideographs.ocd2', 'TSPhrases.ocd2',
       'TSCharactersExt.ocd2', 'TSCharacters.ocd2'}


def required(row):
    path = Path(row[0])
    if path.parts[0] == 'opencc':
        return path.name in t2s or path.suffix in ('.pyd', '.so', '.dylib')
    if path.parts[0] == '_sounddevice_data':
        return path.name in ('libportaudio64bit.dll', 'README.md')
    if path.parts[:2] == ('PySide6', 'translations'):
        return path.name.endswith(('_zh_CN.qm', '_en.qm'))
    # This is a raster Qt Widgets app, not a Qt Quick or OpenGL application.
    return path.name != 'opengl32sw.dll'


a.datas = list(filter(required, a.datas))
a.binaries = list(filter(required, a.binaries))

pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='Duologue', console=False,
          target_arch='arm64' if mac else None,
          icon='NONE' if mac else str(root / 'assets' / 'icon.ico'), upx=False, disable_windowed_traceback=True)
app = COLLECT(exe, a.binaries, a.datas, name='Duologue', upx=False)
if mac:
    BUNDLE(app, name='Duologue.app', icon=str(root / 'assets' / 'icon.icns'),
           bundle_identifier='dev.walle.yisheng', version=version, info_plist={
        'CFBundleDisplayName': 'Duologue', 'CFBundleName': 'Duologue',
        'CFBundleVersion': version, 'CFBundleShortVersionString': version,
        'NSHumanReadableCopyright': '© 2026 Shane Chang',
        'LSApplicationCategoryType': 'public.app-category.productivity',
        'CFBundleDevelopmentRegion': 'zh_CN', 'LSMinimumSystemVersion': '14.0',
        'LSMultipleInstancesProhibited': True, 'NSHighResolutionCapable': True,
        'NSMicrophoneUsageDescription': '会前可在本机检测麦克风。开始双向同传或确认声线试听后，将本人语音发给 Gemini 翻成英文。',
        'NSAudioCaptureUsageDescription': '只采集选定应用的声音。会前电平检测仅在本机进行；开始同传或字幕后发送至 Gemini，不保存录音。',
    })
