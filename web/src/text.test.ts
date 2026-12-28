import { expect, test, vi } from "vitest";

vi.stubGlobal("matchMedia", () => ({ matches: true }));
const { ago, goalCount, readSource, sourceLabel, sourceLabels } = await import("./text");
const { toMarkdown } = await import("./markdown");

test.each([[1, "1 cel"], [2, "2 cele"], [5, "5 celów"], [12, "12 celów"], [22, "22 cele"], [112, "112 celów"]])(
  "%i", (n, text) => expect(goalCount(n)).toBe(text));

test("days are counted by the calendar, not by hours", () => {
  const now = new Date(2026, 11, 22, 0, 30);
  expect(ago(new Date(2026, 11, 21, 23, 50).toISOString(), now)).toBe("wczoraj");
  expect(ago(new Date(2026, 11, 22, 0, 10).toISOString(), now)).toBe("dzisiaj");
  expect(ago(new Date(2026, 11, 23).toISOString(), now)).toBe("dzisiaj"); // the clock of the server is ahead
});

test("a source is split into a document and its part", () => {
  expect(sourceLabel("Wykład 1.md#2")).toBe("Wykład 1.md, część 2");
  expect(readSource("https://www.x.pl/wiki/Szereg_Laurenta.html#3")).toEqual({
    label: "x.pl", page: "Szereg Laurenta", url: "https://www.x.pl/wiki/Szereg_Laurenta.html", part: "3",
  });
  expect(readSource("https://x.pl/a#teoria").url).toBe("https://x.pl/a#teoria");
  expect(readSource("https://x.pl/ca%B3ki.html")).toEqual({ // ISO-8859-2: still a page with a link
    label: "x.pl", page: "ca%B3ki", url: "https://x.pl/ca%B3ki.html", part: null,
  });
  expect(readSource("https://[").url).toBeNull(); // not an address, still shown
  expect(readSource("javascript:alert(1)").url).toBeNull();
});

test("pages of one site can be told apart", () => {
  const pages = ["https://x.pl/a", "https://x.pl/Szereg_Laurenta", "https://y.pl/b", "w.md#1", "w.md#2"];
  expect(sourceLabels(pages)).toEqual([
    "x.pl: a", "x.pl: Szereg Laurenta", "y.pl", "w.md, część 1", "w.md, część 2",
  ]);
  expect(sourceLabels(["https://x.pl/a#1", "https://x.pl/a#2"])).toEqual(["x.pl, część 1", "x.pl, część 2"]);
});

test.each([
  ["2*x*y i a*(b+c)*d", "2\\*x\\*y i a\\*(b+c)\\*d"],
  ["to **ważne** i *też*", "to **ważne** i *też*"],
  ["* punkt", "* punkt"],
  ["\\(a*b\\) i $c*d$", "$a*b$ i $c*d$"],
  ["Wzór: $$x^2$$ koniec", "Wzór: \n\n$$\nx^2\n$$\n\n koniec"],
  ["\\[\\frac{1}{2}\\]", "$$\n\\frac{1}{2}\n$$"],
  ["kosztuje 5$ albo 10$", "kosztuje 5\\$ albo 10\\$"],
  ["`2*x*y`", "`2*x*y`"],
  ["biegun z_0 i a_{-1}", "biegun $z_{0}$ i $a_{-1}$"],
  ["1/(z^2 + 1) i (z - z_0)^-1", "1/($z^{2}$ + 1) i (z - $z_{0}$)$^{-1}$"],
  ["wyklad_residua.md, a_b_plik, x_max", "wyklad_residua.md, a_b_plik, x_max"],
  ["https://x.pl/a_1", "https://x.pl/a_1"],
  ["$z_0$", "$z_0$"],
])("formulas and products: %s", (text, markdown) => expect(toMarkdown(text)).toBe(markdown));
