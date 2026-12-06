import { defineConfig, mergeConfig } from "vitest/config";
// @ts-expect-error The root Vitest config is JavaScript and has no declaration file.
import rootConfig from "../../vitest.root.mjs";

export default mergeConfig(
  rootConfig,
  defineConfig({
    test: {
      globals: true,
      environment: "node",
      typecheck: {
        enabled: false,
      },
    },
  })
) as object;
