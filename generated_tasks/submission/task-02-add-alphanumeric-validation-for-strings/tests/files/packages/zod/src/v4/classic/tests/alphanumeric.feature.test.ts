import { expect, test } from "vitest";
import { alphanumeric, z } from "zod/v4";

test("AC-1: alphanumeric validation for mixed letters and numbers", () => {
  const schema = z.string().check(alphanumeric());

  const validRes = schema.safeParse("User123");
  expect(validRes.success).toBe(true);

  const invalidRes = schema.safeParse("valid_name");
  expect(invalidRes.success).toBe(false);
  // Ensure it fails due to the underscore
  expect(invalidRes.error?.issues[0]?.message).toContain("alphanumeric");
});

test("AC-2: alphanumeric validation for pure letters and pure numbers", () => {
  const schema = z.string().check(alphanumeric());

  const lettersRes = schema.safeParse("HelloWorld");
  expect(lettersRes.success).toBe(true);

  const numbersRes = schema.safeParse("123456");
  expect(numbersRes.success).toBe(true);
});

test("AC-3: alphanumeric validation for spaces and special characters", () => {
  const schema = z.string().check(alphanumeric());

  const spaceRes = schema.safeParse("user name");
  expect(spaceRes.success).toBe(false);

  const specialRes = schema.safeParse("user@domain");
  expect(specialRes.success).toBe(false);
});

test("AC-4: alphanumeric validation for empty string", () => {
  const schema = z.string().check(alphanumeric());

  const emptyRes = schema.safeParse("");
  expect(emptyRes.success).toBe(false);
  // Verify that the error is captured
  if (emptyRes.success) throw new Error("expected failure for empty string");
});

test("Edge Case: alphanumeric validation for symbols and punctuation", () => {
  const schema = z.string().check(alphanumeric());

  const symbolsRes = schema.safeParse("!@#$%^&*()");
  expect(symbolsRes.success).toBe(false);

  const punctuationRes = schema.safeParse("hello.world");
  expect(punctuationRes.success).toBe(false);
});
