import { expect, test } from "vitest";
import { z } from "../index.js";
import { summaryIssueCount } from "../../index.js";

test("AC-1: summaryIssueCount with ZodError containing multiple issues", () => {
  const schema = z.object({
    name: z.string().min(5),
    age: z.number(),
    tags: z.array(z.string())
  });

  // This triggers 3 issues: name too short, age is string, tags is not an array
  const res = schema.safeParse({
    name: "abc",
    age: "twenty",
    tags: 123
  });

  if (res.success) throw new Error("Expected failure");

  const count = summaryIssueCount(res.error);
  expect(count).toBe(3);
});

test("AC-2: summaryIssueCount with raw array of issues", () => {
  const schema = z.object({
    a: z.string(),
    b: z.number(),
    c: z.boolean(),
    d: z.date(),
    e: z.array(z.string())
  });

  // Trigger 5 distinct issues
  const res = schema.safeParse({
    a: 123,
    b: "456",
    c: "true",
    d: "not-a-date",
    e: {}
  });

  if (res.success) throw new Error("Expected failure");

  const issues = res.error.issues;
  // We take exactly 5 issues from the real error to satisfy the "raw array" requirement
  const rawIssues = issues.slice(0, 5);
  
  const count = summaryIssueCount(rawIssues);
  expect(count).toBe(5);
});

test("AC-3: summaryIssueCount with ZodError containing union failures", () => {
  // A union where both options fail, creating multiple issues
  const schema = z.union([
    z.object({ type: z.literal("a"), val: z.number() }),
    z.object({ type: z.literal("b"), val: z.string() })
  ]);

  // This will fail both branches of the union
  const res = schema.safeParse({ type: "c", val: 123 });

  if (res.success) throw new Error("Expected failure");

  const count = summaryIssueCount(res.error);
  // Union errors in Zod v4 typically report all failed branches
  expect(count).toBeGreaterThan(0);
  expect(typeof count).toBe("number");
});

test("AC-4: summaryIssueCount with empty array returns 0", () => {
  const issues: readonly z.core.$ZodIssueBase[] = [];
  const count = summaryIssueCount(issues);
  expect(count).toBe(0);
});

test("Edge Case: ZodError with no issues", () => {
  // Manually creating a ZodError with empty issues via a schema that passes
  const schema = z.string();
  const res = schema.safeParse("valid");
  
  if (!res.success) throw new Error("Expected success");
  
  // We need a ZodError object with an empty issues array
  // Since we can't easily trigger a ZodError with 0 issues via safeParse 
  // (it returns success), we simulate the structure of a ZodError with empty issues
  const emptyError = new z.ZodError([]);
  const count = summaryIssueCount(emptyError);
  expect(count).toBe(0);
});
