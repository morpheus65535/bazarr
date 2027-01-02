import { describe, expect, it } from "vitest";
import { customWorkflow, defaultWorkflow } from "@/tests/mocks/workflows";
import {
  createWorkflowDefinition,
  draftToDefinition,
  nextItemId,
  toWorkflowDraft,
} from "./workflowDraft";

describe("workflowDraft", () => {
  it("builds a blank definition with one providers attempt", () => {
    expect(createWorkflowDefinition()).toEqual({
      version: 1,
      name: "",
      tag: null,
      attempts: [
        {
          id: "a1",
          source: "providers",
          languages: null,
          triggers: ["scheduled", "import", "manual"],
          missingDays: 0,
          transforms: [],
        },
      ],
      finalSteps: [],
    });
  });

  it("keeps only the keys of a definition", () => {
    const definition = draftToDefinition(toWorkflowDraft(customWorkflow));
    const { workflowId, readOnly, ...expected } = customWorkflow;

    expect(workflowId).toBe(1);
    expect(readOnly).toBe(false);
    expect(definition).toStrictEqual(expected);
  });

  it("drops the read-only keys of the default workflow attempts", () => {
    const definition = draftToDefinition(toWorkflowDraft(defaultWorkflow));

    expect(Object.keys(definition.attempts[0]).sort()).toEqual([
      "id",
      "languages",
      "missingDays",
      "source",
      "transforms",
      "triggers",
    ]);
  });

  it("trims the name and turns an empty tag into null", () => {
    const definition = draftToDefinition({
      ...createWorkflowDefinition("  Anime "),
      tag: " ",
    });

    expect(definition.name).toBe("Anime");
    expect(definition.tag).toBeNull();
  });

  it("chooses ids that are not used", () => {
    expect(nextItemId("t", new Set(["a1", "t1", "t3", "f1"]))).toBe("t4");
    expect(nextItemId("a", new Set(["providers"]))).toBe("a1");
  });
});
