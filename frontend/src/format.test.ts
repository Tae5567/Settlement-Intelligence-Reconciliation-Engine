import { describe, expect, it } from "vitest";
import { formatDuration, formatMoney, humanize, ratio } from "./format";

describe("formatMoney", () => {
  it.each([
    [0, "NGN 0.00"],
    [1, "NGN 0.01"],
    [29, "NGN 0.29"],
    [123456789, "NGN 1,234,567.89"],
    [-150, "-NGN 1.50"],
  ])("%i -> %s", (minor, expected) => {
    expect(formatMoney(minor)).toBe(expected);
  });

  it("shows a dash for missing values", () => {
    expect(formatMoney(null)).toBe("—");
  });

  it("refuses non-integer input instead of silently rounding", () => {
    expect(() => formatMoney(1.5)).toThrow();
  });
});

describe("formatDuration", () => {
  it.each([
    [30, "30s"],
    [600, "10 min"],
    [7200, "2.0 h"],
    [3 * 86400, "3.0 days"],
  ])("%i -> %s", (s, expected) => expect(formatDuration(s)).toBe(expected));
});

describe("helpers", () => {
  it("humanizes snake_case", () => expect(humanize("missing_in_merchant")).toBe("Missing in merchant"));
  it("clamps ratios", () => {
    expect(ratio(5, 10)).toBe(0.5);
    expect(ratio(15, 10)).toBe(1);
    expect(ratio(5, 0)).toBe(0);
  });
});
