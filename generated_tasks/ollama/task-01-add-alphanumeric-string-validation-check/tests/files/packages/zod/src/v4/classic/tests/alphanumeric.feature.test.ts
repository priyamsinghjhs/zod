import { expect, test } from "vitest";
import { z, alphanumeric } from "zod/v4";

test("AC-1: Validating alphanumeric strings returns success", () => {
  const schema = z.string().check(alphanumeric());
  
  const res1 = schema.safeParse("User123");
  expect(res1.success).toBe(true);
  
  const res2 = schema.safeParse("abc");
  expect(res2.success).toBe(true);
});

test("AC-2: Validating strings with underscores or spaces returns error", () => {
  const schema = z.string().check(alphanumeric());
  
  const res1 = schema.safeParse("user_123");
  if (res1.success) throw new Error("expected failure for underscore");
  expect(res1.error?.issues[0]!.message).toBe("Input must be alphanumeric");

  const res2 = schema.safeParse("user 123");
  if (res2.success) throw new Error("expected failure for space");
  expect(res2.error?.issues[0]!.message).toBe("Input must be alphanumeric");
});

test("AC-3: Validating strings with special characters returns error", () => {
  const schema = z.string().check(alphanumeric());
  
  const res = schema.safeParse("hello!");
  if (res.success) throw new Error("expected failure for exclamation mark");
  expect(res.error?.issues[0]!.message).toBe("Input must be alphanumeric");
});

test("AC-4: Validating an empty string returns success", () => {
  const schema = z.string().check(alphanumeric());
  
  const res = schema.safeParse("");
  expect(res.success).toBe(true);
});

test("Edge Case: Mixed casing and numbers", () => {
  const schema = z.string().check(alphanumeric());
  
  const res = schema.safeParse("A1b2C3d4");
  expect(res.success).toBe(true);
});
