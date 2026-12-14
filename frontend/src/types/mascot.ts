export const MASCOTS = [
  { id: "fold", name: "折纸生物", description: "纸间藏着好奇，展开新的发现" },
  { id: "glyph", name: "活字精灵", description: "用符号表达，把灵感连起来" },
  { id: "hollow", name: "负形小兽", description: "留一点空白，装下新的想法" },
] as const;

export type MascotId = (typeof MASCOTS)[number]["id"];

export const DEFAULT_MASCOT: MascotId = "glyph";
