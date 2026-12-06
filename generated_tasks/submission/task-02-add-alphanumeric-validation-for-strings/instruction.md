# Add alphanumeric validation for strings

- **Category**: schema_rule
- **Difficulty**: medium
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Adds a new string validation rule to ensure that a string contains only alphanumeric characters (letters and numbers). This is useful for validating identifiers, usernames, or codes where special characters and spaces are prohibited.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `alphanumeric`

### TypeScript Signature

```ts
export function alphanumeric(): checks.$ZodCheck<string>
```

### Required Behavior Rules

- Returns a Zod check for strings.
- Fails if the input string is empty.
- Fails if the string contains any non-alphanumeric characters (spaces, symbols, etc.).
- Passes if the string contains only letters (a-z, A-Z) and numbers (0-9).

### Edge Cases & Error Handling

- Empty string ('') returns a custom error.
- Strings with spaces ('abc 123') fail validation.
- Strings with special characters ('abc!') fail validation.

### Usage Example

```ts
import { z } from 'zod';
import { alphanumeric } from './path-to-module';

const schema = z.string().check(alphanumeric());
const result = schema.safeParse('User123');
console.log(result.success); // true

const emptyResult = schema.safeParse('');
console.log(emptyResult.success); // false
```

## Target Modules

- `packages/zod/src/v4/core/api.ts`
- `packages/zod/src/v4/core/checks.ts`

## Acceptance Criteria

- **AC-1**: z.string().check(alphanumeric()) should successfully parse 'User123' and 'valid_name' should fail if it contains an underscore.
- **AC-2**: z.string().check(alphanumeric()) should successfully parse 'HelloWorld' and '123456'.
- **AC-3**: z.string().check(alphanumeric()) should fail on 'user name' (space) and 'user@domain' (special character).
- **AC-4**: z.string().check(alphanumeric()) should fail on an empty string ''.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
