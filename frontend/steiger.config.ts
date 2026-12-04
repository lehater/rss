import fsd from "@feature-sliced/steiger-plugin";
import { defineConfig } from "steiger";

export default defineConfig([
  fsd.plugin,
  {
    rules: {
      "fsd/forbidden-imports": "error",
      // Steiger only indexes page slices that have a recognizable FSD segment.
      "fsd/no-segmentless-slices": "error",
      "fsd/public-api": "error",
      "fsd/no-public-api-sidestep": "error",
    },
  },
]);
