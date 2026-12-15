import { describe, expect, it } from "vitest";
import { resolveSafeReturnPath } from "./system";

describe("resolveSafeReturnPath", () => {
  const origin = window.location.origin;

  it.each([
    ["/series?wanted=true", "/series?wanted=true"],
    ["/movies#top", "/movies#top"],
    ["/", "/"],
  ])("keeps same-origin path %s", (input, expected) => {
    expect(resolveSafeReturnPath(input)).toBe(expected);
  });

  it.each([
    ["missing value", null],
    ["empty value", ""],
    ["relative without slash", "series"],
    ["absolute URL", "https://evil.example/"],
    ["protocol-relative", "//evil.example/"],
    ["backslash protocol-relative", "/\\evil.example"],
    ["backslash encoded tab", "/\t/evil.example"],
    ["tab protocol-relative", "/\t/evil.example/path"],
    ["newline protocol-relative", "/\n/evil.example"],
    ["login route", "/login"],
    ["login route with query", "/login?returnTo=%2F"],
  ])("rejects %s", (_label, input) => {
    expect(resolveSafeReturnPath(input)).toBeUndefined();
  });

  it("never returns a value whose origin differs from the current page", () => {
    const candidates = [
      "/\\evil.example",
      "/\t/evil.example",
      "/%5Cevil.example",
      "/%09/evil.example",
      "/\\\\evil.example",
    ];
    for (const candidate of candidates) {
      const result = resolveSafeReturnPath(candidate);
      if (result !== undefined) {
        expect(new URL(result, origin).origin).toBe(origin);
      }
    }
  });
});
