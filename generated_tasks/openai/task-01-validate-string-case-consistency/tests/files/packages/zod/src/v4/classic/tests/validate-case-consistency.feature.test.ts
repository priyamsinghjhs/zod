import { expect, test } from "vitest";
import { z, validateCaseConsistency } from "zod/v4";

test("AC-1: lowercase check", () => {
  const res = z.string().check(validateCaseConsistency("lowercase")).safeParse("hello");
  expect(res.success).toBe(true);
});

test("AC-2: uppercase check", () => {
  const res = z.string().check(validateCaseConsistency("uppercase")).safeParse("HELLO");
  expect(res.success).toBe(true);
});

test("AC-3: mixed case check", () => {
  const res = z.string().check(validateCaseConsistency("lowercase")).safeParse("Hello");
  expect(res.success).toBe(false);
});

test("AC-4: mixed case check with pattern", () => {
  const res = z
    .string()
    .check(validateCaseConsistency(/^hello$/))
    .safeParse("hello");
  expect(res.success).toBe(true);
});

test("AC-5: empty string check", () => {
  const res = z.string().check(validateCaseConsistency("lowercase")).safeParse("");
  expect(res.success).toBe(true);
});
