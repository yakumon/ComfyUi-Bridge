import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

app.registerExtension({
    name: "ComfyUi.KritaBridge.FetchButton",
    async beforeRegisterNodeDef(nodeType, nodeData, app) {
        if (nodeData.name === "KritaFreshImageLoader") {
            const onNodeCreated = nodeType.prototype.onNodeCreated;
            nodeType.prototype.onNodeCreated = function () {
                if (onNodeCreated) {
                    onNodeCreated.apply(this, arguments);
                }

                // ===== Kritaから最新を取得するボタン =====
                const btn = this.addWidget("button", "🔄 Fetch Krita (Preview)", "button", async () => {
                    // 入力値を取得するヘルパー関数
                    const getValue = (name) => {
                        const w = this.widgets.find(w => w.name === name);
                        return w ? w.value : null;
                    };
                    
                    const mode = getValue("mode");
                    const layer_index = getValue("layer_index");
                    const host = getValue("host") || "localhost";
                    const port = getValue("port") || 5679;
                    const bg_color = getValue("bg_color") || "#000000";

                    const originalBtnName = btn.name;
                    btn.name = "⏳ Fetching...";
                    app.graph.setDirtyCanvas(true);

                    try {
                        // Python側のカスタムエンドポイントを叩く
                        const response = await api.fetchApi("/krita_bridge/fetch_preview", {
                            method: "POST",
                            body: JSON.stringify({ mode, layer_index, host, port, bg_color }),
                            headers: { "Content-Type": "application/json" }
                        });

                        const data = await response.json();
                        if (data.status === "ok") {
                            // 1. 画像プレビューを更新
                            const imgUrl = api.apiURL(`/view?filename=${encodeURIComponent(data.image)}&subfolder=&type=temp&t=${Date.now()}`);
                            const img = new Image();
                            img.onload = () => {
                                this.imgs = [img];
                                app.graph.setDirtyCanvas(true);
                            };
                            img.src = imgUrl;

                            // 2. テキストプレビューウィジェットの更新（なければ作る）
                            let textWidget = this.widgets.find(w => w.name === "preview_texts");
                            if (!textWidget) {
                                // multiline text widget
                                textWidget = this.addWidget("customtext", "preview_texts", "", () => {}, { multiline: true });
                            }
                            textWidget.value = `Pos:\n${data.pos}\n\nNeg:\n${data.neg}`;
                        } else {
                            alert("Krita Fetch Error: " + data.message);
                        }
                    } catch (err) {
                        alert("Fetch Failed! Make sure Krita is running and the bridge plugin is active.\n" + err.message);
                    } finally {
                        btn.name = originalBtnName;
                        app.graph.setDirtyCanvas(true);
                    }
                });

                // (おまけ) ランダマイザーの挙動補正（念のため残す）
                const seedWidget = this.widgets.find((w) => w.name === "seed");
                const controlWidget = this.widgets.find((w) => w.name === "control_after_generate");
                if (seedWidget && controlWidget) {
                    seedWidget.linkedWidgets = [controlWidget, seedWidget];
                }
            };
        }
    }
});
