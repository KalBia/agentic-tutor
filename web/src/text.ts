// Polish wording of numbers, dates and sources.

export const touch = !matchMedia("(hover: hover) and (pointer: fine)").matches;

/** plural(2, "cel", "cele", "celów") -> "2 cele" */
export function plural(n: number, one: string, few: string, many: string): string {
  const isFew = n % 10 > 1 && n % 10 < 5 && (n % 100 < 12 || n % 100 > 14);
  return `${n} ${n === 1 ? one : isFew ? few : many}`;
}
export const goalCount = (n: number) => plural(n, "cel", "cele", "celów");

export function ago(iso: string, now = new Date()): string {
  const day = (date: Date) => Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86_400_000;
  const days = Math.max(0, day(now) - day(new Date(iso)));
  if (days === 0) return "dzisiaj";
  if (days === 1) return "wczoraj";
  if (days < 14) return `${days} dni temu`;
  if (days < 60) return `${Math.round(days / 7)} tyg. temu`;
  return days < 365 ? `${Math.round(days / 30)} mies. temu` : "ponad rok temu";
}

export const upperFirst = (text: string) => text.charAt(0).toLocaleUpperCase("pl") + text.slice(1);

export type SourceName = { label: string; page: string; url: string | null; part: string | null };

/** Older pages encode Polish letters in ISO-8859-2, which cannot be decoded here. */
const decoded = (text: string): string => {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
};

/** "wykład.md#2" and "https://host/page#2": the number is a part of the document. */
export function readSource(source: string): SourceName {
  const part = /#(\d+)$/.exec(source)?.[1] ?? null;
  const base = part ? source.slice(0, -part.length - 1) : source;
  if (!/^https?:\/\//.test(base)) return { label: base, page: base, url: null, part };
  try {
    const url = new URL(base);
    const host = url.hostname.replace(/^www\./, "");
    const last = decoded(url.pathname.split("/").findLast(Boolean) ?? "");
    const page = last.replaceAll("_", " ").replace(/\.\w{2,5}$/, "");
    return { label: host, page: page || host, url: base, part };
  } catch {
    return { label: base, page: base, url: null, part };
  }
}

/** Short names of sources shown together: the host is enough unless two pages share it. */
export const sourceLabels = (sources: string[]): string[] => {
  const read = sources.map(readSource);
  return read.map(({ label, page, url, part }, n) => {
    const shared = url !== null && read.some((other) => other.label === label && other.page !== page);
    return shared ? `${label}: ${page}${part ? `, część ${part}` : ""}` : sourceLabel(sources[n]);
  });
};

/** With the part, so that two chips of one document can be told apart. */
export const sourceLabel = (source: string): string => {
  const { label, part } = readSource(source);
  return part ? `${label}, część ${part}` : label;
};
