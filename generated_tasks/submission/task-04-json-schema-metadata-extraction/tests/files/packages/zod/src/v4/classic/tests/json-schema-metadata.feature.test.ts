import { expect, test } from "vitest";
import { extractMetadata, z } from "zod/v4";

test("AC-1: description is a standard property and should be ignored", () => {
  const schema = z.string().describe("test");
  // simulate the schema object structure for metadata extraction
  const schemaObj = {
    ...schema,
    description: "test",
  } as any;

  const result = extractMetadata(schemaObj, ["description"]);
  expect(result).toEqual({});
});

test("AC-2: custom_id property should be extracted", () => {
  const schemaObj = {
    type: "string",
    custom_id: "test",
  } as any;

  const result = extractMetadata(schemaObj, ["custom_id"]);
  expect(result).toEqual({ custom_id: "test" });
});

test("AC-3: missing keys should be omitted from result", () => {
  const schemaObj = {
    type: "string",
  } as any;

  const result = extractMetadata(schemaObj, ["meta"]);
  expect(result).toEqual({});
});

test("AC-4: empty keys array returns empty object", () => {
  const schemaObj = {
    type: "string",
    custom_id: "123",
  } as any;

  const result = extractMetadata(schemaObj, []);
  expect(result).toEqual({});
});

test("AC-5: partial existence of keys returns only existing non-standard keys", () => {
  const schemaObj = {
    type: "string",
    prop1: "value",
    prop2: undefined,
  } as any;

  const result = extractMetadata(schemaObj, ["prop1", "prop2"]);
  expect(result).toEqual({ prop1: "value" });
});

test("Complex scenario: mixed standard and custom properties", () => {
  const schemaObj = {
    type: "object",
    properties: {},
    required: [],
    ui_hint: "tooltip",
    internal_id: 999,
    priority: 1,
  } as any;

  const result = extractMetadata(schemaObj, ["type", "ui_hint", "internal_id", "priority", "non_existent"]);

  // 'type' is standard, 'non_existent' is missing
  expect(result).toEqual({
    ui_hint: "tooltip",
    internal_id: 999,
    priority: 1,
  });
});
