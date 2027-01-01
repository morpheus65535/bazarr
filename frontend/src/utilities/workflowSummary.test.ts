import { describe, expect, it } from "vitest";
import { customWorkflow, workflowCapabilities } from "@/tests/mocks/workflows";
import {
  attemptConditionBadges,
  attemptWarnings,
  coverageWarnings,
  defaultAttemptRules,
  describeAttemptConditions,
  describeScoreCondition,
  describeStep,
  describeUsage,
  disabledDefaultSteps,
  joinWords,
  stepWarning,
  summarizeWorkflow,
} from "./workflowSummary";

const names: Record<string, string> = { en: "English", fr: "French" };
const resolve = (code: string) => names[code] ?? code;

const unavailable = (reason: string): Workflow.Availability => ({
  available: false,
  reason,
});

const translate = (
  from: string | null,
  keepSource = true,
): Workflow.TranslateStep => ({
  id: "t1",
  type: "translate",
  from,
  keepSource,
  required: false,
  maxScore: { episode: null, movie: null, operator: "lte" },
});

describe("workflowSummary", () => {
  it("joins words as a sentence", () => {
    expect(joinWords(["a"])).toBe("a");
    expect(joinWords(["a", "b", "c"], "or")).toBe("a, b or c");
  });

  it("describes score conditions with their operator", () => {
    expect(
      describeScoreCondition({ episode: 90, movie: 70, operator: "lte" }),
    ).toBe(
      "Runs only if the score is 90% or lower for episodes and sports and 70% or lower for movies.",
    );
    expect(
      describeScoreCondition({ episode: null, movie: 50, operator: "lt" }),
    ).toBe(
      "Runs only if the score is below 50% for movies. Always runs for episodes and sports.",
    );
    expect(
      describeScoreCondition({ episode: null, movie: null, operator: "lte" }),
    ).toBe("Runs whatever the score.");
  });

  it("names the default source language of a translation", () => {
    expect(describeStep(translate(null), resolve, "en")).toBe(
      "Translate from English to the wanted language.",
    );
    expect(describeStep(translate("fr"), resolve, "en")).toBe(
      "Translate from French to the wanted language.",
    );
  });

  it("describes the conditions of an attempt", () => {
    const [attempt] = customWorkflow.attempts;

    expect(describeAttemptConditions(attempt, resolve)).toBe(
      "Used for French, during scheduled searches, once the subtitle has been missing for 7 days.",
    );
    expect(attemptConditionBadges(attempt, resolve)).toEqual([
      "Only French",
      "Scheduled only",
      "After 7 days",
    ]);
  });

  it("appends what is skipped to the availability reasons", () => {
    const capabilities: Workflow.Capabilities = {
      ...workflowCapabilities,
      sources: {
        ...workflowCapabilities.sources,
        whisper: unavailable("Whisper is not enabled."),
      },
      transforms: {
        ...workflowCapabilities.transforms,
        sync: unavailable("The LAPSE server URL is not set."),
      },
    };

    expect(
      attemptWarnings(
        { ...customWorkflow.attempts[0], source: "whisper", transforms: [] },
        capabilities,
      ),
    ).toEqual(["Whisper is not enabled. This attempt will be skipped."]);
    expect(stepWarning(customWorkflow.finalSteps[0], capabilities)).toBe(
      "The LAPSE server URL is not set. This step will be skipped.",
    );
  });

  it("needs the global source language for a translation without its own", () => {
    const capabilities: Workflow.Capabilities = {
      ...workflowCapabilities,
      transforms: {
        ...workflowCapabilities.transforms,
        translate: { available: true, reason: null, defaultSource: null },
      },
    };

    expect(stepWarning(translate(null), capabilities)).toBe(
      "No source language is selected for the translation. This attempt will be skipped.",
    );
    expect(stepWarning(translate("en"), capabilities)).toBeNull();
  });

  it("warns a command step only when it uses the missing one of the settings", () => {
    const capabilities: Workflow.Capabilities = {
      ...workflowCapabilities,
      transforms: {
        ...workflowCapabilities.transforms,
        command: unavailable("No command is set."),
      },
    };
    const step: Workflow.CommandStep = {
      id: "f3",
      type: "command",
      command: null,
      required: false,
      maxScore: { episode: null, movie: null, operator: "lte" },
    };

    expect(stepWarning(step, capabilities)).toBe(
      "No command is set. This step will be skipped.",
    );
    expect(stepWarning({ ...step, command: "echo" }, capabilities)).toBeNull();
  });

  it.each([
    [undefined, "of the subtitle."],
    [{ force_audio: true }, "with the audio track."],
    [
      { force_audio: true, use_original_language: true },
      "with the original language audio track.",
    ],
    [
      { force_audio: true, auto_use_original_language: true },
      "with the audio track.",
    ],
    [
      { force_audio: false },
      "with the embedded subtitles, or the audio track if there are none.",
    ],
    [
      { force_audio: false, auto_use_original_language: true },
      "with the original language audio track. Without one, it uses the embedded subtitles, or the audio track if there are none.",
    ],
  ])("names the synchronization reference of %o", (subsync, ending) => {
    const step: Workflow.SyncStep = {
      id: "f1",
      type: "sync",
      required: false,
      maxScore: { episode: null, movie: null, operator: "lte" },
    };

    expect(describeStep(step, resolve, null, subsync as Settings.Subsync)).toBe(
      `Realign the timing ${ending}`,
    );
  });

  it("warns about the languages and searches no attempt covers", () => {
    const attempt = (
      languages: string[] | null,
      triggers: Workflow.Trigger[],
    ) =>
      ({
        ...customWorkflow.attempts[0],
        languages,
        triggers,
        transforms: [],
        missingDays: 0,
      }) as Workflow.AttemptDefinition;
    const all: Workflow.Trigger[] = ["scheduled", "import", "manual"];

    expect(coverageWarnings([attempt(null, all)], resolve)).toEqual([]);
    expect(coverageWarnings([attempt(null, [])], resolve)).toEqual([]);
    expect(
      coverageWarnings([attempt(null, ["scheduled", "manual"])], resolve),
    ).toEqual(["Nothing is searched during imports."]);
    expect(coverageWarnings([attempt(["en"], all)], resolve)).toEqual([
      "Languages other than English are never searched.",
    ]);
    expect(
      coverageWarnings(
        [attempt(["en"], all), attempt(null, ["scheduled"])],
        resolve,
      ),
    ).toEqual([
      "Languages other than English are not searched during imports and manual searches.",
    ]);
    expect(
      coverageWarnings(
        [attempt(["fr"], ["scheduled"]), attempt(["en"], all)],
        resolve,
      ),
    ).toEqual([
      "Languages other than French or English are never searched.",
      "French is not searched during imports and manual searches.",
    ]);
  });

  it("does not count a translation for the language it starts from", () => {
    const translating: Workflow.AttemptDefinition = {
      ...customWorkflow.attempts[0],
      languages: null,
      triggers: ["scheduled", "import", "manual"],
      missingDays: 0,
      transforms: [
        {
          id: "t1",
          type: "translate",
          from: null,
          keepSource: true,
          required: false,
          maxScore: { episode: null, movie: null, operator: "lte" },
        },
      ],
    };

    expect(coverageWarnings([translating], resolve, "en")).toEqual([
      "English is never searched.",
    ]);
  });

  it("warns when every attempt that runs on imports waits", () => {
    const delayed: Workflow.AttemptDefinition = {
      ...customWorkflow.attempts[0],
      languages: null,
      triggers: ["scheduled", "import", "manual"],
      transforms: [],
      missingDays: 3,
    };

    expect(coverageWarnings([delayed], resolve)).toEqual([
      "New files get nothing at import: every attempt that runs then waits for days first.",
    ]);
    expect(
      coverageWarnings([delayed, { ...delayed, missingDays: 0 }], resolve),
    ).toEqual([]);
  });

  it("names the languages that get nothing at import", () => {
    const attempt = (languages: string[] | null, missingDays: number) =>
      ({
        ...customWorkflow.attempts[0],
        languages,
        missingDays,
        triggers: ["scheduled", "import", "manual"],
        transforms: [],
      }) as Workflow.AttemptDefinition;

    expect(
      coverageWarnings([attempt(["fr"], 0), attempt(null, 3)], resolve),
    ).toEqual([
      "Languages other than French get nothing at import: every attempt that runs then waits for days first.",
    ]);
  });

  it("counts the media using a workflow", () => {
    expect(describeUsage({ series: 0, movie: 0, sports: 0 })).toBeNull();
    expect(describeUsage({ series: 1, movie: 2, sports: 1 })).toBe(
      "1 series, 2 movies and 1 league",
    );
  });

  it("keeps a modifications step with its own modifications available", () => {
    const capabilities: Workflow.Capabilities = {
      ...workflowCapabilities,
      transforms: {
        ...workflowCapabilities.transforms,
        mods: unavailable("No subtitle modification is selected."),
      },
    };
    const step: Workflow.ModsStep = {
      id: "f2",
      type: "mods",
      mods: null,
      required: false,
      maxScore: { episode: null, movie: null, operator: "lte" },
    };

    expect(stepWarning(step, capabilities)).toBe(
      "No subtitle modification is selected. This step will be skipped.",
    );
    expect(stepWarning({ ...step, mods: ["OCR_fixes"] }, capabilities)).toBe(
      null,
    );
    expect(stepWarning(step, undefined)).toBeNull();
  });

  it("summarises the attempts in order", () => {
    const summary = summarizeWorkflow(
      {
        attempts: [
          { ...customWorkflow.attempts[0], id: "a0", transforms: [] },
          ...customWorkflow.attempts,
        ],
        finalSteps: customWorkflow.finalSteps,
      },
      { resolveLanguageName: resolve, defaultSource: "en" },
    );

    expect(summary.attempts.map((attempt) => attempt.text)).toEqual([
      "During scheduled searches, for French, after 7 days: search your providers.",
      "If that fails, during scheduled searches, for French, after 7 days: search your providers for an English subtitle and translate it. A subtitle you already have in the source language is translated instead of getting a new one.",
    ]);
    expect(summary.finalSteps).toBe(
      "Once found: synchronize it if the score is 90% or lower for episodes and sports and 70% or lower for movies.",
    );
  });

  it("writes out the hidden rules of the default workflow", () => {
    const workflow = {
      attempts: [
        {
          id: "providers-translate",
          source: "providers" as const,
          languages: null,
          triggers: ["scheduled", "import", "manual"] as Workflow.Trigger[],
          missingDays: 0,
          transforms: [translate(null)],
          whisperLastResort: true,
          onlyIfNoSourceFrom: null,
        },
        {
          id: "embedded-translate",
          source: "embedded" as const,
          languages: null,
          triggers: ["scheduled", "import", "manual"] as Workflow.Trigger[],
          missingDays: 0,
          transforms: [{ ...translate(null, false), id: "t2" }],
          whisperLastResort: false,
          onlyIfNoSourceFrom: "providers-translate",
        },
      ],
      finalSteps: [],
    };
    const options = { resolveLanguageName: resolve, defaultSource: "en" };

    expect(
      defaultAttemptRules(workflow.attempts[0], 0, workflow, options),
    ).toContain(
      "During scheduled searches, if no provider reaches the minimum score, a Whisper subtitle is used as a last resort. Single series searches and imports follow their own Whisper settings.",
    );
    expect(
      defaultAttemptRules(workflow.attempts[1], 1, workflow, options),
    ).toContain("Only if no English subtitle was found online.");
    expect(disabledDefaultSteps(workflow).map((item) => item.text)).toEqual([
      "No subtitle modification is selected.",
      "Audio synchronization is turned off.",
      "Custom post-processing is turned off.",
    ]);
  });
});
