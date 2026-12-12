# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：图片批量换底色 v3.2.0（单文件 EXE，12 引擎 + NF Skin）。

用法：
    pip install -r requirements.txt
    pyinstaller app.spec
产物：dist/图片批量换底色_v3.2.0.exe

内置与可商用模型（models/*.onnx，约 730MB）随 EXE 打包进内部资源，
运行时由 base_dir()/res() 从 sys._MEIPASS 读取：
    hivision_modnet.onnx / RMBG-1.4-model.onnx /
    birefnet-general.onnx（BiRefNet general-lite, MIT） /
    inspyrenet-swin-b.onnx（INT8, Apache-2.0） /
    modnet.onnx / human_segmentation_pphumanseg.onnx / u2net.onnx
其中 backgroundremover 复用 u2net.onnx。
受限引擎（RVM/BGMV2/BRIA RMBG/imgly）默认不打包，见 docs 报告。

注意：模型体积大，禁用 UPX 以免打包失败；单文件首启解压需要数十秒。
"""

from PyInstaller.utils.hooks import collect_data_files

# 需要随包携带的数据：图标/插画、模型权重、许可证文本。
datas = []
datas += collect_data_files('engines')
datas += [
    ('assets', 'assets'),
    ('models', 'models'),
    ('licenses', 'licenses'),
]

block_cipher = None

a = Analysis(
    ['图片批量换底色.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=[
        'engines',
        'engines.hivision_engine',
        'engines.liying_engine',
        'engines.matte_depth',
        'engines.onnx_matte',
        'engines.registry',
        'engines.updater',
        'PIL._tkinter_finder',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 本机环境装有 torch/torchvision/scipy/pandas/numba 等与本软件无关的包，
    # PyInstaller 的 hook 会把它们连带拖入；显式排除，避免 EXE 从 ~0.8GB 膨胀到 3.5GB。
    excludes=[
        'torch', 'torchvision', 'torchaudio', 'tensorflow', 'keras',
        'scipy', 'pandas', 'numba', 'llvmlite', 'matplotlib',
        'sklearn', 'jax', 'onnx',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='图片批量换底色_v3.2.0',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,             # 模型总量约 730MB，禁用 UPX 以保证打包稳定
    upx_exclude=[],
    runtime_tmpdir=None,   # 单文件模式
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/app_icon.ico',
)
