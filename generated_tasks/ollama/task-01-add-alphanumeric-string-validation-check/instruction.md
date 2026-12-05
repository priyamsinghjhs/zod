# Add alphanumeric string validation check

- **Category**: schema_rule
- **Difficulty**: medium
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Introduces a new validation rule to ensure a string contains only alphanumeric characters (letters and numbers). This is useful for validating identifiers, usernames, or codes where special characters and whitespace are prohibited.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `alphanumeric`

### TypeScript Signature

```ts
export function alphanumeric(): checks.$ZodCheck<string>
```

### Required Behavior Rules

- Validates that the input string contains only characters from a-z, A-Z, and 0-9
- Returns a custom error message 'Input must be alphanumeric' if non-alphanumeric characters are present
- Allows empty strings as they satisfy the regex pattern

### Edge Cases & Error Handling

- Empty string '' is valid
- Strings with spaces ' ' are invalid
- Strings with underscores '_' are invalid

### Usage Example

```ts
import { alphanumeric } from './path';
const out = alphanumeric().check.safeParse('User123');
console.log(out.success); // true

const out2 = alphanumeric().check.safeParse('User_123');
console.log(out2.success); // false
```

## Target Modules

- `packages/zod/src/v4/core/api.ts`
- `packages/zod/src/v4/core/checks.ts`

## Acceptance Criteria

- **AC-1**: Validating 'User123' or 'abc' returns success.
- **AC-2**: Validating 'user_123' or 'user 123' returns a custom error issue because of the underscore/space.
- **AC-3**: Validating 'hello!' returns an error because of the exclamation mark.
- **AC-4**: Validating an empty string '' returns success as it contains no non-alphanumeric characters.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
