# Native builds: Windows x64 folder or macOS arm64 app, with no runtime extraction.
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_delvewheel_libs_directory

root = Path(SPECPATH)
mac = sys.platform == 'darwin'
if mac:
    datas = []
    binaries = [(str(root / 'build' / 'macos' / 'libYisheng.dylib'), '.')]
else:
    datas, binaries = collect_delvewheel_libs_directory('opencc')
for name in ('result.json', 'zh-to-en.wav', 'en-source.wav'):
    datas.append((str(root / 'samples' / name), 'samples'))

# CredRead constructs a LastWritten timestamp using an import inside win32cred.pyd.
excluded = ['numpy', 'tkinter', 'unittest']
excluded += (['audio', 'sounddevice', 'win32crypt', 'win32cred', 'win32event', 'win32api',
              'win32gui', 'winerror', 'pywintypes'] if mac else ['mac_audio', 'mac_native'])
a = Analysis([str(root / 'main.py')], datas=datas, binaries=binaries,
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
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='Yisheng', console=False,
          target_arch='arm64' if mac else None, icon='NONE', upx=False, disable_windowed_traceback=True)
app = COLLECT(exe, a.binaries, a.datas, name='Yisheng', upx=False)
if mac:
    BUNDLE(app, name='译声.app', bundle_identifier='dev.walle.yisheng', version='1.0.0', info_plist={
        'CFBundleDisplayName': '译声', 'CFBundleName': '译声', 'CFBundleVersion': '1',
        'CFBundleDevelopmentRegion': 'zh_CN', 'LSMinimumSystemVersion': '14.0',
        'LSMultipleInstancesProhibited': True, 'NSHighResolutionCapable': True,
        'NSMicrophoneUsageDescription': '双向同传时，将你选择的麦克风语音发送给 Gemini 翻译成英文。',
        'NSAudioCaptureUsageDescription': '只采集选定的会议应用音频，发送给 Gemini 生成中文字幕，不保存录音。',
    })
