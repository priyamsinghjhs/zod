# Add summarizeIssues for error aggregation

- **Category**: api_extension
- **Difficulty**: easy
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Provides a utility to aggregate multiple Zod issues into a concise summary object. This helps developers quickly identify the primary failure points in large nested objects by grouping issues by their path.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `summarizeIssues`

### TypeScript Signature

```ts
export function summarizeIssues(
```

### Required Behavior Rules

- Input must be a read-only array of $ZodIssueBase objects.
- Output is a record where keys are dot-notated strings representing the issue path.
- Values are arrays of strings containing the error messages for each specific path.
- Paths are derived from the `path` property of the issue object, defaulting to an empty string if the path is empty.

### Edge Cases & Error Handling

- Passing an empty array `[]` returns an empty object `{}`.
- usage_example

## Target Modules

- `packages/zod/src/v4/core/errors.ts`

## Acceptance Criteria

- **AC-1**: Calling `summarizeIssues` with issues at paths `['a', 'b']` and `['a', 'c']` returns `{ 'a.b': ['message1'], 'a.c': ['message2'] }`.
- **AC-2**: Calling `summarizeIssues` with two different issues at the same path `['user', 'id']` returns `{ 'user.id': ['message1', 'message2'] }`.
- **AC-3**: Calling `summarizeIssues` with an empty array returns `{}`.
- **AC-4**: Calling `summarizeIssues` with an issue at an empty path `[]` returns `{ '': ['message'] }`.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
