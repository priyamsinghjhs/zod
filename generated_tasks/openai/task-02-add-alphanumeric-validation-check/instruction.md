# Add alphanumeric validation check

- **Category**: schema_rule
- **Difficulty**: medium
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Introduces a new string validation rule to ensure input contains only alphanumeric characters (letters and numbers). This provides a standard way to validate identifiers, usernames, or codes that should not contain special characters or whitespace.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `alphanumeric`

### TypeScript Signature

```ts
export function alphanumeric(): checks.$ZodCheck<string>
```

### Required Behavior Rules

- Validates that the input string contains only characters from a-z, A-Z, and 0-9.
- Returns a custom error message 'Input must be alphanumeric' if any non-alphanumeric characters are present.
- Allows empty strings as they satisfy the regex pattern ^[a-zA-Z0-9]*$.

### Edge Cases & Error Handling

- Empty string ('') is valid.
- Strings with spaces (' ') are invalid.
- Strings with special characters ('!') are invalid.
- Strings with underscores ('_') are invalid.

### Usage Example

```ts
const out = alphanumeric().check.safeParse('User123');
```

## Target Modules

- `packages/zod/src/v4/core/api.ts`
- `packages/zod/src/v4/core/checks.ts`

## Acceptance Criteria

- **AC-1**: z.string().check(alphanumeric()).parse('User123') returns 'User123'.
- **AC-2**: z.string().check(alphanumeric()).parse('user_123') throws a validation error due to the underscore.
- **AC-3**: z.string().check(alphanumeric()).parse('user 123') throws a validation error due to the space.
- **AC-4**: z.string().check(alphanumeric()).parse('') returns '' (empty string is valid alphanumeric).
- **AC-5**: z.string().check(alphanumeric()).parse('!@#$%^&*()') throws a validation error.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
