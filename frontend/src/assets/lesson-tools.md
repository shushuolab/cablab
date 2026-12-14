# 白板动画工具素材

- `lesson-hand.webp`：透明执笔手，480×512，约35KB。
- `lesson-eraser.webp`：透明板擦，512×344，约43KB。
- `lesson-tools.json`：素材尺寸、显示宽度和接触点。笔尖和擦拭中心均以素材像素为坐标，不可按左上角定位。

前端通过 `utils/lessonDrawingTools.ts` 引入，两张图均随 App 打包，不走课堂素材下载接口。播放器按笔尖接触点沿已有轨迹移动。板擦用于幕间过场：象征性划擦两次，宽擦痕跟随擦拭中心；板擦消失后剩余画面整体淡出。过场跟随音频时间计算。

后端 `app/assets/` 保存完全相同的 WebP 和 JSON，供动画导演查看实际预览；测试核对两端文件一致、透明通道及笔尖位置。旧抽象手 SVG 已替换。

来源：原造型使用项目配置的 Qwen Image 3.0 生成，经用户选定；背景分离使用 imagegen 内置工具，不走 CLI。随后裁去无用透明留白，最长边缩为512像素，用浏览器 Canvas 以0.94质量导出带透明通道的 WebP。原始设计提示词与预览保存在工作区 `output/lesson-drawing-preview/model-generated/`，不随 App 打包。

背景分离提示词（保持原造型）：

**Hand**

> Remove only the white background from this exact existing photograph of a right hand holding a black marker. Produce a truly transparent background with an alpha channel. Preserve the exact original hand anatomy, finger positions, marker shape, nib position, perspective, sleeve, framing, skin color and texture. Keep all hand and marker pixels visually unchanged. Remove the background and the faint background cast shadow; preserve fine antialiased edges without white halos. No new objects, no rewriting, no crops or rotation. This is a precision background-extraction edit for an app animation sprite, not a new hand design.

**Eraser**

> Remove only the white background from this exact photograph of a whiteboard eraser. Output a truly transparent alpha channel. Preserve the exact off-white housing, purple-gray grip, dark felt, all shape, texture, lighting, perspective, and framing. Remove background and background cast shadow; preserve the soft fine felt edge and antialiasing without white fringes. No new design or added objects. This is precision background extraction for an app animation sprite.
