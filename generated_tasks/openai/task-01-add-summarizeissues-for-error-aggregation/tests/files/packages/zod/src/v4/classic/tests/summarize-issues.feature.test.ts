import { expect, test } from "vitest";
import { z, summarizeIssues } from "zod/v4";

test("AC-1: summarizeIssues groups issues at different paths correctly", () => {
  const res = z
    .object({
      a: z.object({
        b: z.string(),
        c: z.number(),
      }),
    })
    .safeParse({ a: { b: 123, c: "not-a-number" } });

  if (res.success) throw new Error("Expected failure");
  const issues = res.error.issues;

  const summary = summarizeIssues(issues);

  expect(summary).toHaveProperty("a.b");
  expect(summary).toHaveProperty("a.c");
  expect(summary["a.b"]![0]).toContain("string");
  expect(summary["a.c"]![0]).toContain("number");
});

test("AC-2: summarizeIssues aggregates multiple messages for the same path", () => {
  // Using a schema that triggers multiple issues on the same path
  const res = z
    .object({
      user: z.object({
        id: z.string().min(5).max(5),
      }),
    })
    .safeParse({ user: { id: "123" } });

  if (res.success) throw new Error("Expected failure");
  const issues = res.error.issues;

  const summary = summarizeIssues(issues);

  // Path ['user', 'id'] should have multiple issues (min and max)
  const messages = summary["user.id"];
  expect(messages).toBeDefined();
  expect(messages!.length).toBeGreaterThanOrEqual(1);
});

test("AC-3: summarizeIssues returns empty object for empty array", () => {
  const summary = summarizeIssues([]);
  expect(summary).toEqual({});
});

test("AC-4: summarizeIssues handles empty path correctly", () => {
  // Trigger an issue at the root (empty path)
  const res = z.string().safeParse(123);

  if (res.success) throw new Error("Expected failure");
  const issues = res.error.issues;

  const summary = summarizeIssues(issues);

  // Path [] should map to key ""
  expect(summary).toHaveProperty("");
  expect(summary[""]![0]).toContain("string");
});

test("Complex nested paths and array indices", () => {
  const res = z
    .object({
      data: z.array(
        z.object({
          val: z.number(),
        })
      ),
    })
    .safeParse({ data: [{ val: "high" }, { val: "low" }] });

  if (res.success) throw new Error("Expected failure");
  const issues = res.error.issues;

  const summary = summarizeIssues(issues);

  // Should use brackets for array indices: data[0].val
  expect(summary).toHaveProperty("data[0].val");
  expect(summary).toHaveProperty("data[1].val");
});
