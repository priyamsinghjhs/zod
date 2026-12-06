import { expect, test } from "vitest";
import { fallbackParse, z } from "zod/v4";

test("AC-1: Primary schema success returns primary result", () => {
  const primary = z.object({ id: z.number() });
  const fallback = z.object({ name: z.string() });
  const input = { id: 123 };

  const result = fallbackParse(primary, fallback, input);

  expect(result.success).toBe(true);
  expect(result.data).toEqual({ id: 123 });
});

test("AC-2: Primary fails, fallback succeeds returns fallback result", () => {
  const primary = z.object({ id: z.number() });
  const fallback = z.object({ name: z.string() });
  // Input matches fallback but not primary
  const input = { name: "fallback_user" };

  const result = fallbackParse(primary, fallback, input);

  expect(result.success).toBe(true);
  expect(result.data).toEqual({ name: "fallback_user" });
});

test("AC-3: Both primary and fallback fail returns fallback error", () => {
  const primary = z.object({ id: z.number() });
  const fallback = z.object({ name: z.string().min(5) });
  // Input fails both (id is missing, name is too short)
  const input = { name: "abc" };

  const res = fallback.safeParse(input);
  if (res.success) throw new Error("Expected failure");
  const issues = res.error.issues;

  const result = fallbackParse(primary, fallback, input);

  expect(result.success).toBe(false);
  // Ensure the error matches the fallback schema's issues
  expect(result.error!.issues).toEqual(issues);
});

test("AC-4: Fallback as z.any() always succeeds on primary failure", () => {
  const primary = z.object({ id: z.number() });
  const fallback = z.any();
  const input = { id: "not-a-number" };

  const result = fallbackParse(primary, fallback, input);

  expect(result.success).toBe(true);
  expect(result.data).toEqual({ id: "not-a-number" });
});

test("Edge Case: Empty input and null values", () => {
  const primary = z.object({ val: z.string() });
  const fallback = z.null();

  const result = fallbackParse(primary, fallback, null);

  expect(result.success).toBe(true);
  expect(result.data).toBeNull();
});
