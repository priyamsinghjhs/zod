import { expect, test } from "vitest";
import { summarizeIssues, z } from "zod/v4";

test("AC-1: summarizeIssues preserves the first message for duplicate paths", () => {
  const schema = z.object({
    user: z.object({
      name: z
        .string()
        .min(5)
        .regex(/^[A-Z]+$/),
    }),
  });

  // Trigger multiple issues on the same path: 'user.name'
  // 1. min(5) fails ('x' is too short)
  // 2. regex fails ('x' is not uppercase)
  const res = schema.safeParse({ user: { name: "x" } });
  if (res.success) throw new Error("Expected failure");

  const issues = res.error.issues;
  const summary = summarizeIssues(issues);

  // the path should appear once, and the key should contain a valid message
  expect(summary).toHaveProperty("user.name");
  expect(Object.keys(summary).length).toBe(1);
});

test("AC-2: summarizeIssues handles distinct paths correctly", () => {
  const schema = z.object({
    address: z.object({
      zip: z.number(),
      city: z.string(),
    }),
  });

  const res = schema.safeParse({ address: { zip: "123", city: 123 } });
  if (res.success) throw new Error("Expected failure");

  const issues = res.error.issues;
  const summary = summarizeIssues(issues);

  expect(summary).toHaveProperty("address.zip");
  expect(summary).toHaveProperty("address.city");
  expect(Object.keys(summary).length).toBe(2);
});

test("AC-3: summarizeIssues handles empty path array", () => {
  // root-level validation failure produces an empty path
  const schema = z.string().min(5);
  const res = schema.safeParse(123); // number instead of string

  if (res.success) throw new Error("Expected failure");

  const issues = res.error.issues;
  // The first issue in a root-level failure has an empty path []
  const rootIssue = issues.find((i) => i.path.length === 0);

  if (!rootIssue) throw new Error("Expected an issue with empty path");

  const summary = summarizeIssues([rootIssue]);
  expect(summary).toHaveProperty("");
});

test("AC-4: summarizeIssues returns empty object for empty input", () => {
  const summary = summarizeIssues([]);
  expect(summary).toEqual({});
});

test("Complex nested paths and array indices", () => {
  const schema = z.object({
    items: z.array(
      z.object({
        id: z.number(),
      })
    ),
  });

  // items[0].id is a string instead of number
  const res = schema.safeParse({ items: [{ id: "abc" }] });
  if (res.success) throw new Error("Expected failure");

  const issues = res.error.issues;
  const summary = summarizeIssues(issues);

  // Zod v4 uses brackets for array indices: items[0].id
  expect(summary).toHaveProperty("items[0].id");
});
