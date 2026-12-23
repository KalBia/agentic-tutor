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

// "z_0", "a_{-1}" and "(z - z_0)^2", which some models write as plain text. One letter and a short
// index, so that names of files and variables stay as they are.
const INDEX = String.raw`(?:\{[^{}\n]{1,12}\}|-?\d+|[A-Za-z])`;
const LETTER = String.raw`(?<![\p{L}\p{N}_\\^/.])[A-Za-z](?:[_^]${INDEX})+`;
const BRACKET = String.raw`(?<=[)\]])\^${INDEX}`;
const PLAIN_FORMULA = new RegExp(String.raw`(?:${LETTER}|${BRACKET})(?![\p{L}\p{N}_])`, "gu");

const asFormula = (text: string) => "$" + text.replace(/([_^])(-?\d+)/g, "$1{$2}") + "$";

const prose = (text: string) =>
  text
    .replace(/\$/g, "\\$") // a lone dollar would open a formula
    .replace(PLAIN_FORMULA, asFormula)
    .replace(/(?<=[\p{L}\p{N})\]])\*(?=[\p{L}\p{N}([\\-])/gu, "\\*"); // 2*x*y is a product, not emphasis
