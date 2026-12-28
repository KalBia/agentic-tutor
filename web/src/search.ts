// Finding subjects and goals the way a student types them: without Polish letters, in another
// grammatical form, by initials ("aisd") or with a typo.

export const plain = (text: string): string =>
  text
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/ł/g, "l");

const WORD = /[\p{L}\p{N}+#]+/gu; // "C", "C++" and "C#" are different subjects

export const words = (text: string): string[] => plain(text).match(WORD) ?? [];

function shared(a: string, b: string): number {
  let n = 0;
  while (n < a.length && a[n] === b[n]) n++;
  return n;
}

/** "równań" finds "równania": the endings differ, the first letters do not. */
const sameWord = (typed: string, word: string): boolean =>
  word.includes(typed) || (typed.length > 4 && shared(typed, word) >= Math.max(4, typed.length - 3));

/** Every typed word is somewhere in the text, or the one typed word is its initials. */
export function fits(text: string, query: string): boolean {
  const typed = words(query);
  const own = words(text);
  if (typed.every((t) => own.some((w) => sameWord(t, w)))) return true;
  const initials = own.map((w) => w[0]).join("");
  return typed.length === 1 && typed[0].length > 1 && initials.startsWith(typed[0]);
}

/** The text cut into parts; `hit` marks what matches the query. */
export function marked(text: string, query: string): { text: string; hit: boolean }[] {
  const letters = [...text];
  // Letter by letter, because the plain form of a letter may have another length.
  const flat = letters.map((letter) => plain(letter).slice(0, 1) || " ").join("");
  const hit = new Array<boolean>(letters.length).fill(false);
  for (const typed of words(query)) {
    const at = flat.indexOf(typed);
    if (at >= 0) hit.fill(true, at, at + typed.length);
    else
      for (const word of flat.matchAll(WORD))
        if (sameWord(typed, word[0])) hit.fill(true, word.index, word.index + shared(typed, word[0]));
  }
  const parts: { text: string; hit: boolean }[] = [];
  letters.forEach((letter, n) => {
    const last = parts.at(-1);
    if (last && last.hit === hit[n]) last.text += letter;
    else parts.push({ text: letter, hit: hit[n] });
  });
  return parts;
}

function typos(a: string, b: string): number {
  let row = Array.from({ length: b.length + 1 }, (_, n) => n);
  for (let n = 1; n <= a.length; n++) {
    const above = row;
    row = [n];
    for (let m = 1; m <= b.length; m++)
      row[m] = Math.min(above[m] + 1, row[m - 1] + 1, above[m - 1] + (a[n - 1] === b[m - 1] ? 0 : 1));
  }
  return row[b.length];
}

/** Names one or two typos away from the query: "Czy chodziło o…". */
export function near(names: string[], query: string): string[] {
  const typed = plain(query.trim());
  if (typed.length < 4) return [];
  const allowed = typed.length > 8 ? 2 : 1;
  return names.filter((name) => plain(name) !== typed && typos(typed, plain(name)) <= allowed);
}

/** Equal for the server too: same_subject() in src/agentic_tutor/api/sessions.py. */
export const sameName = (a: string, b: string): boolean => tidy(a) === tidy(b);
const tidy = (name: string) => name.normalize("NFC").toLowerCase().trim().split(/\s+/).join(" ");

/** A goal the student already has, so they need not look for its materials again. */
export function similar(goals: string[], text: string): string | undefined {
  const typed = words(text).filter((word) => word.length > 3);
  return typed.length > 1 ? goals.find((goal) => fits(goal, typed.join(" "))) : undefined;
}

/** For names of files and addresses, which are not made of words. */
export const includes = (text: string, query: string) => plain(text).includes(plain(query.trim()));
