# Validate String Case Consistency

- **Category**: schema_rule
- **Difficulty**: medium
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Add a new check to ensure a string is either all lowercase or all uppercase, or matches a specific case pattern.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `validateCaseConsistency`

### TypeScript Signature

```ts
export function validateCaseConsistency(
```

### Required Behavior Rules

- Function `validateCaseConsistency` takes a `casePattern` which can be a string ('lowercase', 'uppercase') or a regular expression.
- If `casePattern` is a string, it checks if the input string is in the specified case (lowercase or uppercase). If not, it adds a custom issue to the context.
- If `casePattern` is a regular expression, it checks if the input string matches the pattern. If not, it adds a custom issue to the context.
- The function returns a `$ZodCheck<string>` which can be used to refine strings based on the case pattern.

### Edge Cases & Error Handling

- An empty string should pass the check if `casePattern` is 'lowercase' or 'uppercase'.
- An empty string should fail the check if `casePattern` is a regular expression that does not match the empty string.

### Usage Example

```ts
const out = validateCaseConsistency('lowercase').check('hello').safeParse('hello');
```

## Target Modules

- `packages/zod/src/v4/core/api.ts`

## Acceptance Criteria

- **AC-1**: When using `z.string().check(validateCaseConsistency('lowercase'))`, the string 'hello' should pass.
- **AC-2**: When using `z.string().check(validateCaseConsistency('uppercase'))`, the string 'HELLO' should pass.
- **AC-3**: When using `z.string().check(validateCaseConsistency(/^hello$/))`, the string 'hello' should pass.
- **AC-4**: When using `z.string().check(validateCaseConsistency('lowercase'))`, the string 'Hello' should fail.
- **AC-5**: When using `z.string().check(validateCaseConsistency('uppercase'))`, the string 'hello' should fail.
- **AC-6**: When using `z.string().check(validateCaseConsistency('lowercase'))`, the string '1234' should fail.
- **AC-7**: When using `z.string().check(validateCaseConsistency('uppercase'))`, the string '1234' should fail.
- **AC-8**: When using `z.string().check(validateCaseConsistency('lowercase'))`, the string 'Hello123' should fail.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
