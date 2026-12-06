# JSON Schema Metadata Extraction

- **Category**: feature
- **Difficulty**: medium
- **Repository**: colinhacks/zod (`v4.5.4`)
- **Language / Test Runner**: TypeScript / `vitest`

## Problem Description

Adds a utility to extract non-standard metadata from a Zod schema that is preserved during the JSON Schema conversion process. This allows developers to programmatically retrieve custom properties (like 'ui_hint' or 'internal_id') that are not part of the standard JSON Schema specification but are attached to the Zod schema object.

## Public API & Behavioral Specification

### Public Exports / Entrypoints

- `extractMetadata`

### TypeScript Signature

```ts
export function extractMetadata(
```

### Required Behavior Rules

- Extracts properties from a Zod schema object that are not part of the predefined standard JSON Schema property set.
- Only includes keys explicitly provided in the `keys` array.
- Ignores any key present in the `STANDARD_JSON_SCHEMA_PROPERTIES` list (e.g., 'type', 'properties', 'required').
- Returns a plain object where keys are the requested strings and values are the corresponding values from the schema.
- Skips keys that are not present in the schema or have an `undefined` value.

### Edge Cases & Error Handling

- Providing an empty `keys` array returns an empty object.
- Providing keys that exist in the schema but are standard JSON Schema properties returns an empty object.
- Providing keys that do not exist in the schema results in those keys being omitted from the output.

### Usage Example

```ts
import { extractMetadata } from './schema-utils';

const schema = { customId: '123', priority: 1, type: 'string' };
const metadata = extractMetadata(schema as any, ['customId', 'priority', 'type']);
// Result: { customId: '123', priority: 1 }
```

## Target Modules

- `packages/zod/src/v4/core/json-schema-processors.ts`

## Acceptance Criteria

- **AC-1**: Calling extractMetadata(z.string().describe('test'), ['description']) returns an empty object because 'description' is a standard property.
- **AC-2**: Calling extractMetadata(z.string().describe('test'), ['custom_id']) where the schema has a 'custom_id' property returns { custom_id: 'test' }.
- **AC-3**: Calling extractMetadata(z.object({ a: z.string() }), ['meta']) returns an empty object if 'meta' is missing.
- **AC-4**: Calling extractMetadata(z.string(), []) returns an empty object.
- **AC-5**: Calling extractMetadata(z.string(), ['prop1', 'prop2']) where only 'prop1' exists returns { prop1: 'value' }.

## Constraints

- Preserve full backwards compatibility with all existing Zod v4 schemas, types, and exports.
- Do not break any existing tests in `packages/zod`.
- Follow Zod TypeScript conventions (`strict` typing, zero `console.*` calls in runtime/tests).
