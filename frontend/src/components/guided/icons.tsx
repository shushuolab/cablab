/**
 * 引导式创建对话页图标集 — 内联 SVG(stroke=currentColor),与 tab bar 同惯例。
 * 统一 24 viewBox / strokeWidth 2 / round cap,尺寸由 width/height 控制。
 */

import type { FC, SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function base({ size = 20, ...rest }: IconProps): SVGProps<SVGSVGElement> {
  return {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 2,
    strokeLinecap: "round",
    strokeLinejoin: "round",
    "aria-hidden": true,
    ...rest,
  };
}

/** 发送(纸飞机) */
export const IconSend: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M22 2 11 13" />
    <path d="M22 2 15 22l-4-9-9-4Z" />
  </svg>
);

/** 新方案(方框+笔) */
export const IconNewPlan: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
    <path d="M18.4 2.6a2.1 2.1 0 0 1 3 3L12 15l-4 1 1-4Z" />
  </svg>
);

/** 下箭头(展开/收起, 旋转由 CSS 控制) */
export const IconChevron: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="m6 9 6 6 6-6" />
  </svg>
);

/** 重试(逆时针箭头) */
export const IconRetry: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
    <path d="M3 3v5h5" />
  </svg>
);

/** 备注(铅笔) */
export const IconNote: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" />
  </svg>
);

/** 知识点期望(气泡+铅笔): 对这个知识点叮嘱 AI 一句 */
export const IconKpNote: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 9.9 9.9 0 0 1-3.2-.5L3 21l1.6-4.6A8.4 8.4 0 1 1 21 11.5Z" />
    <path d="m14.5 8.5-4 4-1 2.5 2.5-1 4-4a1.4 1.4 0 0 0-1.5-1.5Z" />
  </svg>
);

/** AI  sparkle */
export const IconSparkle: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9Z" />
    <path d="M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9Z" />
  </svg>
);

/** 章节(分层列表) */
export const IconOutline: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M4 6h16" />
    <path d="M7 12h13" />
    <path d="M7 18h13" />
    <circle cx="4" cy="12" r="0.6" fill="currentColor" />
    <circle cx="4" cy="18" r="0.6" fill="currentColor" />
  </svg>
);

/** 信息提示 */
export const IconInfo: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 16v-5" />
    <circle cx="12" cy="8" r="0.5" fill="currentColor" />
  </svg>
);

/** 对勾 */
export const IconCheck: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="m4 12.5 5 5L20 6.5" />
  </svg>
);

/** 灯泡(首进提示) */
export const IconBulb: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M9 18h6" />
    <path d="M10 21h4" />
    <path d="M12 3a6 6 0 0 0-4 10.5c.8.7 1.3 1.5 1.5 2.5h5c.2-1 .7-1.8 1.5-2.5A6 6 0 0 0 12 3Z" />
  </svg>
);

/** 附件(回形针, 上传学习素材入口) */
export const IconAttach: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
  </svg>
);

/** 文件(素材行图标) */
export const IconFile: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" />
    <path d="M14 2v5h6" />
  </svg>
);

/** 关闭(弹层收起) */
export const IconClose: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M18 6 6 18" />
    <path d="m6 6 12 12" />
  </svg>
);

/** 垃圾桶(删除素材) */
export const IconTrash: FC<IconProps> = (p) => (
  <svg {...base(p)}>
    <path d="M3 6h18" />
    <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" />
    <path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
  </svg>
);
