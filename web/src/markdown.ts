// The model writes Markdown with LaTeX, but not always the way remark-math reads it.

const MATH_OR_CODE =
  /(```[\s\S]*?```|`[^`\n]+`|\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?!\s)[^$\n]+?(?<!\s)\$(?!\d))/;

export function toMarkdown(text: string): string {
  return text
    .split(MATH_OR_CODE)
    .map((part, n) => {
      if (n % 2 === 0) return prose(part);
      if (part.startsWith("`")) return part;
      if (part.startsWith("$$") || part.startsWith("\\[")) return `\n\n$$\n${part.slice(2, -2).trim()}\n$$\n\n`;
      return part.startsWith("\\(") ? `$${part.slice(2, -2).trim()}$` : part;
    })
    .join("")
    .trim();
}

const prose = (text: string) =>
  text
    .replace(/\$/g, "\\$") // a lone dollar would open a formula
    .replace(/(?<=[\p{L}\p{N})\]])\*(?=[\p{L}\p{N}([\\-])/gu, "\\*"); // 2*x*y is a product, not emphasis
