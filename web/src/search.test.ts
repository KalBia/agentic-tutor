import { describe, expect, test } from "vitest";
import { fits, marked, near, sameName, similar } from "./search";

describe("fits", () => {
  test.each([
    ["Równania różniczkowe", "rozniczkowe"],
    ["Równania różniczkowe", "równań"],
    ["Algorytmy i struktury danych", "aisd"],
    ["Liczyć całki z twierdzenia o residuach", "residuum całka"],
    ["Język C++", "c++"],
    ["Теория групп", "групп"],
    ["Cokolwiek", ""],
  ])("%s is found by %s", (text, query) => expect(fits(text, query)).toBe(true));

  test.each([
    ["Algebra liniowa", "analiza"],
    ["Analiza zespolona", "analiza matematyczna"],
    ["Język C", "c++"],
    ["Algebra liniowa", "ax"],
  ])("%s is not found by %s", (text, query) => expect(fits(text, query)).toBe(false));
});

test("the matching part is marked in the original spelling", () => {
  const hits = (text: string, query: string) =>
    marked(text, query).filter((part) => part.hit).map((part) => part.text);
  expect(hits("Równania różniczkowe", "rozn")).toEqual(["różn"]);
  expect(hits("Równania różniczkowe", "równań")).toEqual(["Równan"]);
  expect(marked("Łódź", "odz")).toEqual([{ text: "Ł", hit: false }, { text: "ódź", hit: true }]);
  expect(marked("Analiza", "")).toEqual([{ text: "Analiza", hit: false }]);
});

test("a typo suggests an existing name, the exact name does not", () => {
  const names = ["Analiza zespolona", "Algebra liniowa", "Fizyka"];
  expect(near(names, "analiza zespolna")).toEqual(["Analiza zespolona"]);
  expect(near(names, "Fizyka")).toEqual([]);
  expect(near(names, "Fiz")).toEqual([]);
});

test("names are compared like on the server", () => {
  expect(sameName(" analiza  ZESPOLONA", "Analiza zespolona")).toBe(true);
  expect(sameName("Rozniczki", "Różniczki")).toBe(false);
  expect(sameName("C", "C++")).toBe(false);
});

test("a similar goal is found from at least two meaningful words", () => {
  const goals = ["Badać szeregi", "Liczyć całki z twierdzenia o residuach"];
  expect(similar(goals, "liczyć całki residuami")).toBe(goals[1]);
  expect(similar(goals, "liczyć")).toBeUndefined();
  expect(similar(goals, "liczyć pochodne")).toBeUndefined();
});
