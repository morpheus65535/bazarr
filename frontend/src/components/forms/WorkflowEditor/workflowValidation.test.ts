import { describe, expect, it } from "vitest";
import { createAttempt, createStep, WorkflowDraft } from "./workflowDraft";
import {
  serverErrorsToIssues,
  validateWorkflowDraft,
} from "./workflowValidation";

const draft = (overrides: Partial<WorkflowDraft> = {}): WorkflowDraft => ({
  version: 1,
  name: "Anime",
  tag: null,
  attempts: [createAttempt("a1")],
  finalSteps: [],
  ...overrides,
});

const messages = (value: WorkflowDraft) =>
  validateWorkflowDraft(value).map((issue) => issue.message);

describe("validateWorkflowDraft", () => {
  it("accepts a valid draft", () => {
    expect(validateWorkflowDraft(draft())).toEqual([]);
  });

  it("requires a name that is not the default one", () => {
    expect(messages(draft({ name: " " }))).toEqual([
      "Give this workflow a name.",
    ]);
    expect(messages(draft({ name: "Default workflow" }))).toEqual([
      "This name belongs to the default workflow.",
    ]);
  });

  it("requires an attempt, a search kind and chosen languages", () => {
    expect(messages(draft({ attempts: [] }))).toEqual([
      "Add at least one attempt.",
    ]);
    expect(
      validateWorkflowDraft(
        draft({
          attempts: [{ ...createAttempt("a1"), languages: [], triggers: [] }],
        }),
      ).map((issue) => issue.control),
    ).toEqual(["languages", "triggers"]);
  });

  it("requires a translation for existing subtitles, at most one", () => {
    expect(
      messages(draft({ attempts: [createAttempt("a1", "existing")] })),
    ).toEqual(["Existing subtitles must be translated."]);
    expect(
      messages(
        draft({
          attempts: [
            {
              ...createAttempt("a1"),
              transforms: [
                createStep("t1", "translate"),
                createStep("t2", "translate"),
              ],
            },
          ],
        }),
      ),
    ).toEqual(["An attempt can only translate once."]);
  });

  it("checks command text, chosen modifications and thresholds", () => {
    const sync = createStep("f3", "sync");
    const issues = validateWorkflowDraft(
      draft({
        finalSteps: [
          {
            ...(createStep("f1", "command") as Workflow.CommandStep),
            command: " ",
          },
          { ...(createStep("f2", "mods") as Workflow.ModsStep), mods: [] },
          {
            ...(sync as Workflow.SyncStep),
            maxScore: { episode: 101, movie: 2.5, operator: "lte" },
          },
        ],
      }),
    );

    expect(issues.map((issue) => [issue.itemId, issue.control])).toEqual([
      ["f1", "command"],
      ["f2", "mods"],
      ["f3", "episode"],
      ["f3", "movie"],
    ]);
  });
});

describe("serverErrorsToIssues", () => {
  const submitted = draft({
    attempts: [
      { ...createAttempt("a1"), transforms: [createStep("t1", "sync")] },
      createAttempt("a2"),
    ],
  });

  it("matches errors to items by id, also after a move", () => {
    const moved = { ...submitted, attempts: [...submitted.attempts].reverse() };
    const issues = serverErrorsToIssues(
      [
        {
          path: ["attempts", 0, "transforms", 0, "maxScore", "episode"],
          itemId: "t1",
          code: "invalid_value",
          message: "Must be between 0 and 100.",
        },
        {
          path: ["name"],
          itemId: null,
          code: "duplicate_value",
          message: "This name is already used.",
        },
      ],
      submitted,
      moved,
    );

    expect(issues).toEqual([
      {
        field: "attempts",
        itemId: "t1",
        control: "episode",
        message: "Must be between 0 and 100.",
      },
      { field: "name", message: "This name is already used." },
    ]);
  });

  it("leaves out the errors of fields changed since", () => {
    const issues = serverErrorsToIssues(
      [
        {
          path: ["name"],
          itemId: null,
          code: "duplicate_value",
          message: "This name is already used.",
        },
        {
          path: [],
          itemId: null,
          code: "invalid_value",
          message: "A text contains an invalid character.",
        },
      ],
      submitted,
      { ...submitted, name: "Other" },
    );

    expect(issues).toEqual([
      { field: "workflow", message: "A text contains an invalid character." },
    ]);
  });
});
