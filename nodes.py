"""
nodes.py
KritaFreshImageLoader — キャッシュなしURLイメージローダーノード
Krita側の krita_bridge.py と連携して使用します。

モード選択とレイヤー番号はノードUI上で設定でき、
URLを手打ちする必要はありません。
"""

import os
import time
import requests
import json
from aiohttp import web
import server
from io import BytesIO
import numpy as np
import torch
from PIL import Image, ImageOps
import folder_paths


class KritaFreshImageLoader:
    """
    Krita Bridge から毎回フレッシュに画像を取得するComfyUIカスタムノード。

    モード:
      - layer : /layer-png/layer{index} を取得（レイヤー番号を指定）
      - canvas: /canvas-png を取得（全レイヤー合成画像）

    キャッシュ対策:
      1. HTTPヘッダに Cache-Control: no-cache を付与
      2. URLにランダムクエリ ?_t=<ms> を自動付加
      3. fingerprint_inputs() で常に現在時刻を返し、ComfyUIに強制再実行させる
    """

    # モードの選択肢
    MODES = ["layer", "canvas"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                # モード選択: layer か canvas
                "mode": (cls.MODES, {"default": "layer"}),
                # レイヤー番号（mode="layer" のときのみ有効）
                "layer_index": (
                    "INT",
                    {"default": 1, "min": 1, "max": 99, "step": 1},
                ),
                # 接続先ホスト
                "host": (
                    "STRING",
                    {"default": "localhost", "multiline": False},
                ),
                # 接続先ポート
                "port": (
                    "INT",
                    {"default": 5679, "min": 1, "max": 65535},
                ),
                # 透過部分の背景色 (HEX)
                "bg_color": (
                    "STRING",
                    {"default": "#FFFFFF", "multiline": False},
                ),
                # 強制更新用トリガー（UIでrandomize等を選べるように名前を "seed" にする）
                "seed": (
                    "INT",
                    {"default": 0, "min": 0, "max": 0xffffffffffffffff, "control_after_generate": True},
                ),
            }
        }

    RETURN_TYPES = ("IMAGE", "MASK", "STRING", "STRING")
    RETURN_NAMES = ("image", "mask", "pos", "neg")
    FUNCTION = "load"
    CATEGORY = "image/krita"
    OUTPUT_NODE = False  # ギャラリー等のアセットに登録されるのを防ぐためFalse

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        """常に再実行させるため、毎度変化する値（NaN）を返す"""
        return float("NaN")

    def load(self, mode: str, layer_index: int, host: str, port: int, bg_color: str, seed: int):
        """画像とテキストを取得し、UIプレビュー情報と共に返す。"""

        # ── URLを自動組み立て
        base = f"http://{host}:{port}"
        if mode == "layer":
            url = f"{base}/layer-png/layer{layer_index}"
        else:
            url = f"{base}/canvas-png"

        # タイムスタンプクエリを付加してHTTPレベルのキャッシュを回避
        nocache_url = f"{url}?_t={int(time.time() * 1000)}"

        headers = {
            "Cache-Control": "no-cache, no-store",
            "Pragma": "no-cache",
        }

        try:
            response = requests.get(nocache_url, headers=headers, timeout=10)
            response.raise_for_status()
        except requests.exceptions.RequestException as e:
            raise RuntimeError(
                f"[KritaFreshImageLoader] 画像の取得に失敗しました: {e}\nURL: {nocache_url}"
            ) from e

        # PIL で画像を開く（EXIF 回転補正も行う）
        img = Image.open(BytesIO(response.content))
        img = ImageOps.exif_transpose(img)

        # ── マスク生成と背景色合成
        if "A" in img.getbands():
            # 指定された背景色でキャンバスを作り、その上にアルファ付き画像を合成する
            bg = Image.new("RGB", img.size, bg_color)
            bg.paste(img, mask=img.getchannel("A"))
            img_rgb = bg

            # マスクテンソル作成（ComfyUI の慣例に従い、透明 → 1.0 / 不透明 → 0.0 に反転）
            alpha = np.array(img.getchannel("A")).astype(np.float32) / 255.0
            mask = torch.from_numpy(1.0 - alpha)
        else:
            img_rgb = img.convert("RGB")
            mask = torch.zeros((img.height, img.width), dtype=torch.float32)

        # ── RGB テンソルに変換
        rgb = np.array(img_rgb).astype(np.float32) / 255.0
        image = torch.from_numpy(rgb).unsqueeze(0)  # shape: [1, H, W, 3]

        label = f"layer{layer_index}" if mode == "layer" else "canvas"
        print(
            f"[KritaFreshImageLoader] 取得成功 [{label}]: {img.width}x{img.height} "
            f"{'(アルファあり)' if 'A' in img.getbands() else '(アルファなし)'}"
        )

        # ── テキスト取得
        pos_text = ""
        neg_text = ""
        if mode == "layer":
            text_url = f"{base}/layer-text/layer{layer_index}{nocache_url[nocache_url.find('?'):]}"
            try:
                text_res = requests.get(text_url, headers=headers, timeout=5)
                if text_res.status_code == 200:
                    data = text_res.json()
                    text_dict = data.get("text", {})
                    if isinstance(text_dict, dict):
                        pos_text = text_dict.get("pos", "")
                        neg_text = text_dict.get("neg", "")
                    elif isinstance(text_dict, str):
                        pos_text = text_dict
            except Exception as e:
                print(f"[KritaFreshImageLoader] テキスト取得警告: {e}")

        # ── ギャラリー拡張機能などに「生成物」と誤認されないよう、画像の一時保存とUIプレビュー出力を削除（A案）
        ui_result = {}
        
        # UIテキスト（テキスト情報だけはノード上に文字で表示させる）
        if mode == "layer" and (pos_text or neg_text):
            ui_result["text"] = [f"Pos: {pos_text}\nNeg: {neg_text}"]

        if ui_result:
            return {
                "ui": ui_result,
                "result": (image, mask.unsqueeze(0), pos_text, neg_text)
            }
        else:
            return {"result": (image, mask.unsqueeze(0), pos_text, neg_text)}


class KritaImagePreview:
    """
    画像をパススルーしながらノードUI上にプレビュー表示するノード。
    入力: IMAGE（必須）、MASK（オプション）
    出力: IMAGE、MASK（そのまま通過）
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
            },
            "optional": {
                "mask": ("MASK",),
            },
        }

    RETURN_TYPES = ("IMAGE", "MASK")
    RETURN_NAMES = ("image", "mask")
    FUNCTION = "preview"
    CATEGORY = "image/krita"
    OUTPUT_NODE = False  # ギャラリー等のアセットに登録されるのを防ぐためFalse

    def preview(self, image, mask=None):
        """画像を一時ファイルに保存してプレビュー用URLをUIに返し、テンソルはそのまま出力する。"""

        temp_dir = folder_paths.get_temp_directory()
        preview_images = []

        # バッチ内の各フレームを保存
        for i in range(image.shape[0]):
            # テンソル → PIL（float32[0-1] → uint8[0-255]）
            arr = (image[i].numpy() * 255).clip(0, 255).astype("uint8")
            pil_img = Image.fromarray(arr, "RGB")

            filename = f"krita_preview_{time.time_ns()}_{i}.png"
            filepath = os.path.join(temp_dir, filename)
            pil_img.save(filepath, "PNG")

            preview_images.append({
                "filename": filename,
                "subfolder": "",  # temp_dir 直下
                "type": "temp",
            })

        # mask が渡されなかった場合はゼロマスクを生成
        if mask is None:
            mask = torch.zeros(
                (image.shape[0], image.shape[1], image.shape[2]),
                dtype=torch.float32
            )

        print(f"[KritaImagePreview] プレビュー保存: {len(preview_images)}枚")

        # ui キーでプレビュー情報、result キーでテンソルをパススルー
        return {"ui": {"images": preview_images}, "result": (image, mask)}


# ===== UIのボタンからKritaの画像をフェッチしてプレビューするためのエンドポイント =====
@server.PromptServer.instance.routes.post("/krita_bridge/fetch_preview")
async def krita_bridge_fetch_preview(request):
    try:
        data = await request.json()
        host = data.get("host", "localhost")
        port = data.get("port", 5679)
        mode = data.get("mode", "layer")
        layer_index = data.get("layer_index", 1)
        bg_color = data.get("bg_color", "#000000")

        base = f"http://{host}:{port}"
        if mode == "layer":
            url = f"{base}/layer-png/layer{layer_index}"
        else:
            url = f"{base}/canvas-png"

        nocache_url = f"{url}?_t={int(time.time() * 1000)}"
        headers = {
            "Cache-Control": "no-cache, no-store",
            "Pragma": "no-cache"
        }

        # 画像取得
        response = requests.get(nocache_url, headers=headers, timeout=10)
        response.raise_for_status()

        img = Image.open(BytesIO(response.content))
        img = ImageOps.exif_transpose(img)

        # マスクと背景色処理
        if "A" in img.getbands():
            bg = Image.new("RGB", img.size, bg_color)
            bg.paste(img, mask=img.getchannel("A"))
            img_rgb = bg
        else:
            img_rgb = img.convert("RGB")

        # 一時ディレクトリにプレビュー用保存
        temp_dir = folder_paths.get_temp_directory()
        filename = f"krita_preview_btn_{time.time_ns()}.png"
        filepath = os.path.join(temp_dir, filename)
        img_rgb.save(filepath, "PNG")

        # テキスト取得
        pos_text = ""
        neg_text = ""
        if mode == "layer":
            text_url = f"{base}/layer-text/layer{layer_index}{nocache_url[nocache_url.find('?'):]}"
            try:
                t_res = requests.get(text_url, headers=headers, timeout=5)
                if t_res.status_code == 200:
                    t_data = t_res.json().get("text", {})
                    if isinstance(t_data, dict):
                        pos_text = t_data.get("pos", "")
                        neg_text = t_data.get("neg", "")
                    elif isinstance(t_data, str):
                        pos_text = t_data
            except Exception:
                pass

        return web.json_response({
            "status": "ok",
            "image": filename,
            "pos": pos_text,
            "neg": neg_text
        })
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)
