/**
 * Convert Markdown to plain text by stripping syntax markers.
 */
export function markdownToPlainText(md: string): string {
  return (
    md
      // Remove fenced code blocks
      .replace(/```[\s\S]*?```/g, "")
      // Remove inline code backticks
      .replace(/`([^`]+)`/g, "$1")
      // Remove images, keep alt text
      .replace(/!\[([^\]]*)\]\([^)]+\)/g, "$1")
      // Remove links, keep link text
      .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
      // Remove bold / italic markers
      .replace(/(\*{1,2}|_{1,2})([^*_]+)\1/g, "$2")
      // Remove heading markers
      .replace(/^#{1,6}\s+/gm, "")
      // Remove unordered list markers
      .replace(/^[\s]*[-*+]\s+/gm, "")
      // Remove ordered list markers
      .replace(/^\s*\d+\.\s+/gm, "")
      // Remove blockquote markers
      .replace(/^\s*>\s?/gm, "")
      // Remove horizontal rules
      .replace(/^[-=]{3,}\s*$/gm, "")
      // Remove HTML tags
      .replace(/<[^>]+>/g, "")
      // Collapse whitespace
      .replace(/\s+/g, " ")
      .trim()
  );
}
