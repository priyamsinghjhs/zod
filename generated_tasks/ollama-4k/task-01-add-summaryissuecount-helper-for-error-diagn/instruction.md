# Add summaryIssueCount helper for error diagnostics

- **Category**: api_extension
- **Difficulty**: easy
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Provides a utility to quickly count the total number of issues within a ZodError or a raw list of issues. This is useful for high-level error reporting where the user only needs to know the magnitude of the validation failure without parsing the full error tree.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `summaryIssueCount`

### TypeScript Signature

```ts
export function summaryIssueCount(error: z.core.$ZodError<any> | readonly z.core.$ZodIssueBase[]): number
```

### Required Behavior Rules

- Accepts either a ZodError object or a read-only array of ZodIssueBase objects.
- If the input is an object containing an 'issues' key, it counts the elements in that 'issues' array.
- If the input is an array, it counts the number of elements in that array.
- Returns a non-negative integer representing the total count of issues.

### Edge Cases & Error Handling

- Passing an empty array [] returns 0.
- Passing a ZodError object with an empty issues array returns 0.

### Usage Example

```ts
import { z } from 'zod';

const schema = z.object({ name: z.string().min(5) });
const result = schema.safeParse({ name: 'abc' });

if (!result.success) {
  const out = summaryIssueCount(result.error.issues);
  console.log(out); // 1
}

const manualIssues = [] as readonly z.ZodIssue[];
const out2 = summaryIssueCount(manualIssues);
console.log(out2); // 0
```

## Target Modules

- `packages/zod/src/v4/core/errors.ts`

## Acceptance Criteria

- **AC-1**: Calling summaryIssueCount with a $ZodError containing a nested object with 2 issues and a top-level issue returns 3.
- **AC-2**: Calling summaryIssueCount with a raw array of 5 $ZodIssueBase objects returns 5.
- **AC-3**: Calling summaryIssueCount with a $ZodError containing a union with multiple failed options returns the sum of all issues across all failed options.
- **AC-4**: Calling summaryIssueCount with an empty array of $ZodIssueBase returns 0.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
