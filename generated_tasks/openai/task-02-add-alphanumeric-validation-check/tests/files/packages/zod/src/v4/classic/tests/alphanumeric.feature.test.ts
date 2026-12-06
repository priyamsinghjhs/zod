import { expect, test } from "vitest";
import { alphanumeric, z } from "zod/v4";

test("AC-1: valid alphanumeric string", () => {
  const schema = z.string().check(alphanumeric());
  const res = schema.safeParse("User123");
  expect(res.success).toBe(true);
  if (res.success) {
    expect(res.data).toBe("User123");
  } else {
    throw new Error("Expected success for 'User123'");
  }
});

test("AC-2: underscore is invalid", () => {
  const schema = z.string().check(alphanumeric());
  const res = schema.safeParse("user_123");
  expect(res.success).toBe(false);
  if (res.success) throw new Error("Expected failure for 'user_123'");
  expect(res.error?.issues[0]!.message).toBe("Input must be alphanumeric");
});

test("AC-3: space is invalid", () => {
  const schema = z.string().check(alphanumeric());
  const res = schema.safeParse("user 123");
  expect(res.success).toBe(false);
  if (res.success) throw new Error("Expected failure for 'user 123'");
  expect(res.error?.issues[0]!.message).toBe("Input must be alphanumeric");
});

test("AC-4: empty string is valid", () => {
  const schema = z.string().check(alphanumeric());
  const res = schema.safeParse("");
  expect(res.success).toBe(true);
  if (res.success) {
    expect(res.data).toBe("");
  } else {
    throw new Error("Expected success for empty string");
  }
});

test("AC-5: special characters are invalid", () => {
  const schema = z.string().check(alphanumeric());
  const res = schema.safeParse("!@#$%^&*()");
  expect(res.success).toBe(false);
  if (res.success) throw new Error("Expected failure for special characters");
  expect(res.error?.issues[0]!.message).toBe("Input must be alphanumeric");
});
