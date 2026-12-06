# Fallback Validation Strategy

- **Category**: behavior_change
- **Difficulty**: medium
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Introduces a `fallbackParse` utility that attempts to validate data against a primary schema and, upon failure, automatically attempts validation against a secondary 'fallback' schema. This is useful for handling legacy data formats or optional structural variations where a secondary valid state is known.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `fallbackParse`

### TypeScript Signature

```ts
export const fallbackParse
```

### Required Behavior Rules

- Attempts primary schema validation first.
- Returns primary validation result immediately if successful.
- Executes fallback schema validation only if primary validation fails.
- Returns the result of the fallback validation if primary fails.
- Preserves the ParseContext across both validation attempts.

### Edge Cases & Error Handling

- Value matching both schemas returns primary result
- Value matching neither returns fallback failure
- Empty object/array input handled by schemas
- Undefined value handled by schemas

### Usage Example

```ts
const result = fallbackParse(primarySchema, fallbackSchema, inputData);
```

## Target Modules

- `packages/zod/src/v4/classic/parse.ts`

## Acceptance Criteria

- **AC-1**: When the primary schema succeeds, the result must have `success: true` and the data from the primary schema.
- **AC-2**: When the primary schema fails but the fallback schema succeeds, the result must have `success: true` and the data from the fallback schema.
- **AC-3**: When both the primary and fallback schemas fail, the result must have `success: false` and the `error` object must contain the issues from the fallback schema.
- **AC-4**: If the fallback schema is provided as a schema that always succeeds (e.g., `z.any()`), a primary failure must always result in a success with the original value.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
