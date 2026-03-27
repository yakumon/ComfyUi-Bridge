# krita_bridge.py
# Krita <-> 外部ツール 双方向HTTPブリッジプラグイン

import threading
import json
import base64
import io
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from krita import Krita, Extension, InfoObject, DockWidget
from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, QTimer
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QPushButton, QTextEdit
)


PORT = 5679
server_instance = None
server_thread = None

# ─────────────────────────────────────────
# レイヤーメモストア
# ─────────────────────────────────────────
# { doc_key: { layer_name: text } } の形式でメモリに保持
_layer_text_store: dict = {}

# ドキュメントAnnotationのキー名
_ANNOTATION_KEY = "krita_bridge_meta"


def _doc_key(doc) -> str:
    """ドキュメントを識別するキーを返す（ファイル名 or タイトル）"""
    return doc.fileName() or doc.name()


def load_text_store(doc) -> dict:
    """ドキュメントのAnnotationからレイヤーメモをロードしてキャッシュに反映する"""
    key = _doc_key(doc)
    annotation = doc.annotation(_ANNOTATION_KEY)
    if annotation:
        try:
            data = json.loads(bytes(annotation).decode("utf-8"))
            _layer_text_store[key] = data.get("layer_text", {})
        except Exception:
            _layer_text_store.setdefault(key, {})
    else:
        _layer_text_store.setdefault(key, {})
    return _layer_text_store[key]


def save_text_store(doc):
    """キャッシュの内容をドキュメントのAnnotationにJSONで書き込む"""
    key = _doc_key(doc)
    store = _layer_text_store.get(key, {})
    payload = json.dumps({"layer_text": store}, ensure_ascii=False).encode("utf-8")
    doc.setAnnotation(_ANNOTATION_KEY, "Krita Bridge Layer Text", QByteArray(payload))


def get_layer_text(doc, layer_name: str) -> str:
    """指定レイヤーのメモ文字列を返す（なければ空文字）"""
    key = _doc_key(doc)
    return _layer_text_store.get(key, {}).get(layer_name, "")


def set_layer_text(doc, layer_name: str, text: str):
    """指定レイヤーのメモを設定してAnnotationに保存する"""
    key = _doc_key(doc)
    _layer_text_store.setdefault(key, {})
    _layer_text_store[key][layer_name] = text
    save_text_store(doc)


# ─────────────────────────────────────────
# ユーティリティ
# ─────────────────────────────────────────

def node_to_dict(node):
    """レイヤーノードを辞書に変換"""
    return {
        "name": node.name(),
        "type": node.type(),
        "visible": node.visible(),
        "opacity": node.opacity(),
        "blending_mode": node.blendingMode(),
        "locked": node.locked(),
        "children": [node_to_dict(c) for c in node.childNodes()],
    }


def find_node_by_name(nodes, name):
    """名前でレイヤーを再帰検索"""
    for node in nodes:
        if node.name() == name:
            return node
        found = find_node_by_name(node.childNodes(), name)
        if found:
            return found
    return None


def layer_to_png_bytes(node, doc):
    """レイヤーのピクセルデータをPNGバイト列に変換"""
    w = doc.width()
    h = doc.height()

    # ピクセルデータ取得（BGRA 8bit）
    pixel_data = node.pixelData(0, 0, w, h)

    # QImageに変換
    qimage = QImage(pixel_data, w, h, QImage.Format_ARGB32)

    # PNGバイト列に変換
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    qimage.save(buffer, "PNG")
    return bytes(buffer.data())


def layer_to_png_base64(node, doc):
    """レイヤーのピクセルデータをPNGのbase64に変換"""
    return base64.b64encode(layer_to_png_bytes(node, doc)).decode("utf-8")


def png_base64_to_layer(b64_str, node, doc):
    """base64 PNG をレイヤーに書き込む"""
    png_bytes = base64.b64decode(b64_str)
    qimage = QImage()
    qimage.loadFromData(png_bytes, "PNG")

    # BGRA に変換
    qimage = qimage.convertToFormat(QImage.Format_ARGB32)

    w = qimage.width()
    h = qimage.height()

    # QImage → bytes
    ptr = qimage.bits()
    ptr.setsize(w * h * 4)
    pixel_bytes = bytes(ptr)

    node.setPixelData(QByteArray(pixel_bytes), 0, 0, w, h)
    doc.refreshProjection()


# ─────────────────────────────────────────
# HTTPハンドラー
# ─────────────────────────────────────────

class KritaBridgeHandler(BaseHTTPRequestHandler):

    def log_message(self, format, *args):
        pass  # Kritaのコンソールがうるさくなるのを防ぐ

    def send_json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, code, message):
        self.send_json(code, {"error": message})

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    # ── GET ──────────────────────────────

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        krita = Krita.instance()
        doc = krita.activeDocument()

        # ドキュメントなし
        if not doc and path != "/ping":
            self.send_error_json(503, "No active document")
            return

        # GET /ping
        if path == "/ping":
            self.send_json(200, {"status": "ok", "port": PORT})

        # GET /document
        elif path == "/document":
            self.send_json(200, {
                "name": doc.name(),
                "width": doc.width(),
                "height": doc.height(),
                "resolution": doc.resolution(),
                "color_model": doc.colorModel(),
                "color_depth": doc.colorDepth(),
            })

        # GET /layers  →  レイヤーツリー一覧
        elif path == "/layers":
            nodes = doc.topLevelNodes()
            self.send_json(200, {
                "layers": [node_to_dict(n) for n in nodes]
            })

        # GET /layer/<name>  →  指定レイヤーをPNG base64で返す
        elif path.startswith("/layer/"):
            layer_name = path[len("/layer/"):]
            node = find_node_by_name(doc.topLevelNodes(), layer_name)
            if not node:
                self.send_error_json(404, f"Layer '{layer_name}' not found")
                return
            b64 = layer_to_png_base64(node, doc)
            self.send_json(200, {
                "name": layer_name,
                "width": doc.width(),
                "height": doc.height(),
                "png_base64": b64,
            })

        # GET /layer-png/<n>  →  PNGバイナリ直接返す（ComfyUI URL loadノード用）
        elif path.startswith("/layer-png/"):
            layer_name = path[len("/layer-png/"):]
            node = find_node_by_name(doc.topLevelNodes(), layer_name)
            if not node:
                self.send_error_json(404, f"Layer '{layer_name}' not found")
                return
            png_bytes = layer_to_png_bytes(node, doc)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png_bytes)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(png_bytes)

        # GET /viewer  →  ブラウザ確認用HTMLビューワー（?layer=<name> でレイヤー指定）
        elif path == "/viewer":
            qs = parse_qs(parsed.query)
            # layer パラメータがなければデフォルトは layer1
            layer_name = qs.get("layer", ["layer1"])[0]
            html = f"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Krita Bridge Viewer</title>
  <style>
    body {{
      margin: 0;
      background: #1a1a2e;
      color: #eee;
      font-family: 'Segoe UI', sans-serif;
      display: flex;
      flex-direction: column;
      align-items: center;
      padding: 20px;
      gap: 16px;
    }}
    h1 {{ font-size: 1.2rem; color: #a78bfa; margin: 0; }}
    .controls {{
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
      justify-content: center;
    }}
    input {{
      background: #2d2d44;
      color: #eee;
      border: 1px solid #a78bfa;
      border-radius: 6px;
      padding: 6px 12px;
      font-size: 0.95rem;
      width: 160px;
    }}
    button {{
      background: #7c3aed;
      color: white;
      border: none;
      border-radius: 6px;
      padding: 8px 20px;
      font-size: 0.95rem;
      cursor: pointer;
      transition: background 0.2s;
    }}
    button:hover {{ background: #6d28d9; }}
    #img-wrap {{
      border: 2px solid #a78bfa;
      border-radius: 8px;
      overflow: hidden;
      max-width: 100%;
    }}
    img {{ display: block; max-width: 90vw; max-height: 80vh; }}
    #status {{ font-size: 0.85rem; color: #94a3b8; }}
  </style>
</head>
<body>
  <h1>🎨 Krita Bridge Viewer</h1>
  <div class="controls">
    <input id="layer-input" type="text" value="{layer_name}" placeholder="レイヤー名">
    <button onclick="refresh()">🔄 更新</button>
  </div>
  <div id="status">レイヤー: {layer_name}</div>
  <div id="img-wrap">
    <img id="preview" src="/layer-png/{layer_name}?t=0" alt="preview">
  </div>
  <script>
    function refresh() {{
      const layerName = document.getElementById('layer-input').value.trim();
      const t = Math.floor(Math.random() * 1e12);
      document.getElementById('preview').src = '/layer-png/' + layerName + '?t=' + t;
      document.getElementById('status').textContent = 'レイヤー: ' + layerName + '  (t=' + t + ')';
    }}
    // ページロード時に1回更新
    window.onload = () => refresh();
  </script>
</body>
</html>"""
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        # GET /canvas  →  フラットな合成画像をPNG base64で返す
        elif path == "/canvas":
            node = doc.rootNode()
            b64 = layer_to_png_base64(node, doc)
            self.send_json(200, {
                "width": doc.width(),
                "height": doc.height(),
                "png_base64": b64,
            })

        # GET /canvas-png  →  合成画像をPNGバイナリ直接返す（ComfyUI URL loadノード用）
        elif path == "/canvas-png":
            node = doc.rootNode()
            png_bytes = layer_to_png_bytes(node, doc)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png_bytes)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(png_bytes)

        # GET /layer-text/<name>  →  レイヤーのメモ文字列をJSONで返す
        elif path.startswith("/layer-text/"):
            layer_name = path[len("/layer-text/"):]
            load_text_store(doc)
            text = get_layer_text(doc, layer_name)
            self.send_json(200, {"layer": layer_name, "text": text})

        else:
            self.send_error_json(404, "Unknown endpoint")

    # ── POST ─────────────────────────────

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        # ボディ読み取り
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self.send_error_json(400, "Invalid JSON")
            return

        krita = Krita.instance()
        doc = krita.activeDocument()

        if not doc:
            self.send_error_json(503, "No active document")
            return

        # POST /layer/<name>  →  指定レイヤーに画像を書き込む
        if path.startswith("/layer/"):
            layer_name = path[len("/layer/"):]
            node = find_node_by_name(doc.topLevelNodes(), layer_name)

            # レイヤーが存在しない場合は新規作成
            if not node:
                node = doc.createNode(layer_name, "paintlayer")
                doc.rootNode().addChildNode(node, None)

            b64 = data.get("png_base64")
            if not b64:
                self.send_error_json(400, "png_base64 is required")
                return

            png_base64_to_layer(b64, node, doc)
            self.send_json(200, {"status": "ok", "layer": layer_name})

        # POST /layer/new  →  新規空レイヤーを作成
        elif path == "/layer/new":
            name = data.get("name", "Bridge Layer")
            node = doc.createNode(name, "paintlayer")
            doc.rootNode().addChildNode(node, None)
            doc.refreshProjection()
            self.send_json(200, {"status": "ok", "layer": name})

        # POST /refresh  →  Kritaのプロジェクションを更新
        elif path == "/refresh":
            doc.refreshProjection()
            self.send_json(200, {"status": "ok"})

        # POST /layer-text/<name>  →  レイヤーにメモを書き込む
        elif path.startswith("/layer-text/"):
            layer_name = path[len("/layer-text/"):]
            text = data.get("text")
            if text is None:
                self.send_error_json(400, "'text' field is required")
                return
            load_text_store(doc)
            set_layer_text(doc, layer_name, text)
            self.send_json(200, {"status": "ok", "layer": layer_name})

        else:
            self.send_error_json(404, "Unknown endpoint")


# ─────────────────────────────────────────
# サーバー管理
# ─────────────────────────────────────────

def start_server():
    global server_instance, server_thread
    if server_instance:
        return

    server_instance = HTTPServer(("localhost", PORT), KritaBridgeHandler)
    server_thread = threading.Thread(
        target=server_instance.serve_forever,
        daemon=True,
        name="KritaBridgeServer",
    )
    server_thread.start()
    print(f"[KritaBridge] サーバー起動: http://localhost:{PORT}")


def stop_server():
    global server_instance, server_thread
    if server_instance:
        server_instance.shutdown()
        server_instance = None
        server_thread = None
        print("[KritaBridge] サーバー停止")


# ─────────────────────────────────────────
# レイヤーメモ ドッカーウィジェット
# ─────────────────────────────────────────

class KritaBridgeTextDocker(DockWidget):
    """選択中レイヤーのメモを表示・編集するドッカーパネル"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Bridge: レイヤーメモ")
        self._current_layer_name = None  # 現在表示中のレイヤー名
        self._setup_ui()
        self._setup_timer()

    def _setup_ui(self):
        """UIウィジェットを構築する"""
        container = QWidget()
        layout = QVBoxLayout()
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # レイヤー名表示ラベル
        self._layer_label = QLabel("(レイヤー未選択)")
        self._layer_label.setStyleSheet(
            "font-weight: bold; color: #6a5acd; padding: 2px;"
        )
        layout.addWidget(self._layer_label)

        # メモ編集エリア
        self._text_edit = QTextEdit()
        self._text_edit.setPlaceholderText("このレイヤーへのメモを入力...")
        layout.addWidget(self._text_edit)

        # 保存ボタン
        save_btn = QPushButton("💾 保存")
        save_btn.clicked.connect(self._save_current)
        layout.addWidget(save_btn)

        container.setLayout(layout)
        self.setWidget(container)

    def _setup_timer(self):
        """300msごとに選択レイヤーの変化を監視するタイマーを起動する"""
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._check_layer_change)
        self._timer.start(300)

    def _get_active_node(self):
        """現在の選択レイヤーノードを返す（なければNone）"""
        krita = Krita.instance()
        doc = krita.activeDocument()
        if not doc:
            return None, None
        return doc, doc.activeNode()

    def _check_layer_change(self):
        """タイマーから呼び出される。選択レイヤーが変わっていたらUIを更新する。"""
        doc, node = self._get_active_node()

        # レイヤーがない場合はクリア
        if not node:
            if self._current_layer_name is not None:
                self._current_layer_name = None
                self._layer_label.setText("(レイヤー未選択)")
                self._text_edit.setPlainText("")
            return

        layer_name = node.name()

        # 変化がなければ何もしない
        if layer_name == self._current_layer_name:
            return

        # 前のレイヤーのメモを自動保存してから切り替える
        if self._current_layer_name is not None:
            self._save_for(doc, self._current_layer_name)

        # 新しいレイヤーの情報をロード
        self._current_layer_name = layer_name
        self._layer_label.setText(f"📄 {layer_name}")
        load_text_store(doc)
        text = get_layer_text(doc, layer_name)
        # シグナルを一時的にブロックして不要なイベントを防ぐ
        self._text_edit.blockSignals(True)
        self._text_edit.setPlainText(text)
        self._text_edit.blockSignals(False)

    def _save_for(self, doc, layer_name: str):
        """指定レイヤー名で現在のテキストを保存する"""
        if doc and layer_name:
            set_layer_text(doc, layer_name, self._text_edit.toPlainText())

    def _save_current(self):
        """保存ボタン押下時: 現在のレイヤーにテキストを保存する"""
        doc, node = self._get_active_node()
        if not doc or not node:
            return
        self._save_for(doc, node.name())
        print(f"[KritaBridge] メモ保存: {node.name()}")

    def canvasChanged(self, canvas):
        """ドキュメント/キャンバス切り替え時に状態をリセットする"""
        self._current_layer_name = None
        self._layer_label.setText("(レイヤー未選択)")
        self._text_edit.setPlainText("")


# ─────────────────────────────────────────
# Krita Extension
# ─────────────────────────────────────────

class KritaBridgeExtension(Extension):

    def __init__(self, parent):
        super().__init__(parent)

    def setup(self):
        pass

    def createActions(self, window):
        # メニューにトグルアクションを追加
        action_start = window.createAction(
            "krita_bridge_start", "Bridge: サーバー起動", "tools/scripts"
        )
        action_start.triggered.connect(start_server)

        action_stop = window.createAction(
            "krita_bridge_stop", "Bridge: サーバー停止", "tools/scripts"
        )
        action_stop.triggered.connect(stop_server)


# 登録と起動は __init__.py で行う
