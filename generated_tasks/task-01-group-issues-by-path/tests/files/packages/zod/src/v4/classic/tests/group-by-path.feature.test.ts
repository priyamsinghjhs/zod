import { expect, test } from "vitest";
import { z, groupByPath } from "zod/v4";

// Test case 1: Single issue with a simple path
test("Single issue with a simple path", () => {
  const res = z.string().safeParse(123);
  if (!res.success) {
    const issues = res.error.issues;
    expect(groupByPath(issues)).toEqual({
      "": [issues[0]],
    });
  }
});

// Test case 2: Multiple issues with nested paths
test("Multiple issues with nested paths", () => {
  const res = z
    .object({
      user: z.object({
        name: z.string(),
        age: z.number(),
      }),
    })
    .safeParse({ user: { name: 123, age: "x" } });
  if (!res.success) {
    const issues = res.error.issues;
    expect(groupByPath(issues)).toEqual({
      "user.name": [issues[0]],
      "user.age": [issues[1]],
    });
  }
});

// Test case 3: Case-sensitive paths
test("Case-sensitive paths", () => {
  const res = z
    .object({
      User: z.object({
        name: z.string(),
        age: z.number(),
      }),
    })
    .safeParse({ User: { name: 123, age: "x" } });
  if (!res.success) {
    const issues = res.error.issues;
    expect(groupByPath(issues)).toEqual({
      "User.name": [issues[0]],
      "User.age": [issues[1]],
    });
  }
});

// Test case 4: Empty input array
test("Empty input array", () => {
  const res = z.object({}).safeParse({});
  if (!res.success) {
    const issues = res.error.issues;
    expect(groupByPath(issues)).toEqual({});
  }
});

// Test case 5: Multiple issues with different paths
test("Multiple issues with different paths", () => {
  const res = z
    .object({
      user: z.object({
        name: z.string(),
        age: z.number(),
      }),
      items: z.array(z.object({ t: z.union([z.string(), z.boolean()]) })),
    })
    .safeParse({ user: { name: 123, age: "x" }, items: [{ t: 123 }] });
  if (!res.success) {
    const issues = res.error.issues;
    expect(groupByPath(issues)).toEqual({
      "user.name": [issues[0]],
      "user.age": [issues[1]],
      "items[0].t": [issues[2]],
    });
  }
});
