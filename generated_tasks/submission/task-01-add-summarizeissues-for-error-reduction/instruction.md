# Add summarizeIssues for error reduction

- **Category**: api_extension
- **Difficulty**: easy
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

A helper function to aggregate multiple validation issues into a single summary object by path. This is useful for large forms or complex objects where users only want to see one error message per field rather than a list of every failed constraint.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `summarizeIssues`

### TypeScript Signature

```ts
export function summarizeIssues(issues: readonly z.core.$ZodIssueBase[]): Record<string, string>
```

### Required Behavior Rules

- Input must be a read-only array of ZodIssueBase objects.
- Converts the issue path array into a dot-notated string key (e.g., ['a', 'b'] becomes 'a.b').
- Returns a record where keys are dot-notated paths and values are the first encountered issue message for that path.
- Subsequent issues for the same path do not overwrite the first message recorded.
- Returns an empty object if the input array is empty.

### Edge Cases & Error Handling

- Empty input array returns an empty object.
- Issues with empty paths result in an empty string key.
- Multiple issues on the same path only preserve the first message encountered.

### Usage Example

```ts
import { z } from 'zod';
import { summarizeIssues } from './path-to-module';

const issues = [
  { path: ['user', 'id'], message: 'Required' },
  { path: ['user', 'id'], message: 'Invalid format' },
  { path: ['email'], message: 'Invalid email' }
] as const;

const summary = summarizeIssues(issues);
// Result: { 'user.id': 'Required', 'email': 'Invalid email' }
```

## Target Modules

- `packages/zod/src/v4/core/errors.ts`

## Acceptance Criteria

- **AC-1**: Calling `summarizeIssues` with issues at paths `['user', 'name']` and `['user', 'name']` returns a record with a single entry for 'user.name'.
- **AC-2**: Calling `summarizeIssues` with issues at paths `['address', 'zip']` and `['address', 'city']` returns a record with two distinct keys.
- **AC-3**: Calling `summarizeIssues` with an issue at an empty path `[]` returns a record with an empty string key `''`.
- **AC-4**: Calling `summarizeIssues` with an empty array of issues returns an empty object `{}`.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
