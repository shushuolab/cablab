import handUrl from "@/assets/lesson-hand.webp";
import eraserUrl from "@/assets/lesson-eraser.webp";
import metadataText from "@/assets/lesson-tools.json?raw";

interface DrawingTool {
  file: string;
  width: number;
  height: number;
  anchor: { x: number; y: number };
  displayWidth: number;
}

const metadata = JSON.parse(metadataText) as { hand: DrawingTool; eraser: DrawingTool };

/** 两种工具均随App打包；anchor为笔尖/擦拭接触点，不是图片左上角。 */
export const lessonDrawingTools = {
  hand: { ...metadata.hand, url: handUrl },
  eraser: { ...metadata.eraser, url: eraserUrl },
};
