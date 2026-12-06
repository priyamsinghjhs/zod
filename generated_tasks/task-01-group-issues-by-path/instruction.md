# Group Issues by Path

- **Category**: api_extension
- **Difficulty**: easy
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Adds a utility function to group Zod issues by their paths, making it easier to analyze and debug complex validation errors.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `groupByPath`

### TypeScript Signature

```ts
export function groupByPath(issues: readonly z.core.$ZodIssueBase[]): Record<string, z.core.$ZodIssueBase[]>
```

### Required Behavior Rules

- returns an object where keys are dot-separated paths of issues and values are arrays of issues at that path

### Edge Cases & Error Handling

- returns an empty object for an empty input array

### Usage Example

```ts
const res = z.object({ name: z.string() }).safeParse({ name: 123 }); if (!res.success) { const out = groupByPath(res.error); }
```

## Target Modules

- `packages/zod/src/v4/core/errors.ts`

## Acceptance Criteria

- **AC-1**: Given a Zod schema with multiple nested fields, calling `groupByPath` on an array of issues should return an object where each key is a path and the value is an array of issues related to that path.
- **AC-2**: When an issue is nested within another issue (e.g., in a tuple or object), it should be grouped under the path of its parent.
- **AC-3**: Paths are compared case-sensitively, meaning 'path' and 'Path' should be treated as different paths.
- **AC-4**: An empty array of issues should return an empty object.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
