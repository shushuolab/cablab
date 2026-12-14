/** 文件素材展示相关的纯格式化工具。 */

/** 字节数格式化为易读字符串(B/KB/MB)。 */
export function formatFileSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
  if (bytes >= 1024) return `${Math.max(1, Math.round(bytes / 1024))}KB`;
  return `${bytes}B`;
}

/** 提取字数量格式化(>=1000 显示 k)。 */
export function formatCharCount(chars: number): string {
  return chars >= 1000 ? `${Math.round(chars / 1000)}k` : `${chars}`;
}

/** 文件类型的中文展示名。 */
export const FILE_TYPE_LABELS: Record<string, string> = {
  pdf: "PDF",
  docx: "Word",
  xlsx: "Excel",
  txt: "TXT",
  web: "网页",
};
