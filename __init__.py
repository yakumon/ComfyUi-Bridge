"""
__init__.py
ComfyUi-Bridge カスタムノードパッケージの初期化ファイル。
ComfyUI がこのファイルを読み込んでノードを登録します。

NOTE:
  krita_bridge/ 配下は Krita プラグイン側のコードです。
  ComfyUI 起動時には読み込まれません（Krita 内で直接実行されます）。
"""

from .nodes import KritaFreshImageLoader, KritaImagePreview

# ComfyUI に登録するノードのマッピング
NODE_CLASS_MAPPINGS = {
    "KritaFreshImageLoader": KritaFreshImageLoader,
    "KritaImagePreview": KritaImagePreview,
}

# ノードリストに表示される名前
NODE_DISPLAY_NAME_MAPPINGS = {
    "KritaFreshImageLoader": "Krita Fresh Image Loader 🎨",
    "KritaImagePreview": "Krita Image Preview 🖼️",
}
__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]

WEB_DIRECTORY = "./js"
