import { cloneDeep } from "lodash";
import { allTriggers } from "@/utilities/workflowSummary";

// The editor edits a definition directly. While editing, an attempt limited
// to some languages may have none chosen yet (`[]`), and a modifications step
// choosing its own modifications may have none yet: validation reports both.
export type WorkflowDraft = Workflow.Definition;

// Who holds a step: the id of an attempt, or `null` for the final steps.
export type StepOwner = string | null;

export const noScoreCondition = (): Workflow.ScoreCondition => ({
  episode: null,
  movie: null,
  operator: "lte",
});

/**
 * Build an attempt with no condition.
 *
 * @param id - Id of the attempt, unique in the workflow.
 * @param source - Where the subtitle comes from.
 * @returns The attempt.
 */
export const createAttempt = (
  id: string,
  source: Workflow.SourceType = "providers",
): Workflow.AttemptDefinition => ({
  id,
  source,
  languages: null,
  triggers: [...allTriggers],
  missingDays: 0,
  transforms: [],
});

/**
 * Build a step with the defaults of the schema.
 *
 * @param id - Id of the step, unique in the workflow.
 * @param type - What the step does.
 * @returns The step.
 */
export const createStep = (
  id: string,
  type: Workflow.TransformType,
): Workflow.Transform => {
  const base = { id, required: false, maxScore: noScoreCondition() };

  switch (type) {
    case "translate":
      return { ...base, type, from: null, keepSource: true };
    case "sync":
      return { ...base, type };
    case "mods":
      return { ...base, type, mods: null };
    case "command":
      return { ...base, type, command: null };
  }
};

/**
 * Build the definition of a new workflow: one search of the providers for
 * every language, and no final step. Its name is empty until the user gives
 * one.
 *
 * @param name - Name of the workflow.
 * @returns The definition, ready for the editor.
 */
export const createWorkflowDefinition = (name = ""): Workflow.Definition => ({
  version: 1,
  name,
  tag: null,
  attempts: [createAttempt("a1")],
  finalSteps: [],
});

const copyScore = (
  condition: Workflow.ScoreCondition | null | undefined,
): Workflow.ScoreCondition => ({
  episode: condition?.episode ?? null,
  movie: condition?.movie ?? null,
  operator: condition?.operator ?? "lte",
});

// Copy a step with the keys of its type only.
const copyStep = (step: Workflow.Transform): Workflow.Transform => {
  const base = {
    id: step.id,
    required: step.required,
    maxScore: copyScore(step.maxScore),
  };

  switch (step.type) {
    case "translate":
      return {
        ...base,
        type: step.type,
        from: step.from ?? null,
        keepSource: step.keepSource ?? true,
      };
    case "sync":
      return { ...base, type: step.type };
    case "mods":
      return {
        ...base,
        type: step.type,
        mods: step.mods === null ? null : [...step.mods],
      };
    case "command":
      return { ...base, type: step.type, command: step.command ?? null };
  }
};

const copyFinalStep = (step: Workflow.FinalStep): Workflow.FinalStep =>
  copyStep(step) as Workflow.FinalStep;

// Copy an attempt without the read-only keys of the default workflow.
const copyAttempt = (
  attempt: Workflow.AttemptDefinition,
): Workflow.AttemptDefinition => ({
  id: attempt.id,
  source: attempt.source,
  languages: attempt.languages === null ? null : [...attempt.languages],
  triggers: [...attempt.triggers],
  missingDays: attempt.missingDays,
  transforms: attempt.transforms.map(copyStep),
});

/**
 * Make the draft of a workflow. Only the keys of a definition are kept, so an
 * Item can be given as it is.
 *
 * @param workflow - Saved workflow or new definition.
 * @returns An independent copy.
 */
export const toWorkflowDraft = (
  workflow: Workflow.Definition | Workflow.Item,
): WorkflowDraft => ({
  version: 1,
  name: workflow.name,
  tag: workflow.tag ?? null,
  attempts: workflow.attempts.map(copyAttempt),
  finalSteps: workflow.finalSteps.map(copyFinalStep),
});

/**
 * Make the definition the API receives from a draft: the name is trimmed and
 * an empty tag is `null`. It has exactly the keys of the API.
 *
 * @param draft - Draft of the editor.
 * @returns The definition.
 */
export const draftToDefinition = (draft: WorkflowDraft): Workflow.Definition =>
  cloneDeep({
    version: 1,
    name: draft.name.trim(),
    tag: draft.tag?.trim() ? draft.tag.trim() : null,
    attempts: draft.attempts.map(copyAttempt),
    finalSteps: draft.finalSteps.map(copyFinalStep),
  });

/**
 * List every id of the attempts and steps of a workflow.
 *
 * @param draft - Draft of the editor.
 * @returns The ids.
 */
export const collectIds = (draft: WorkflowDraft): Set<string> =>
  new Set([
    ...draft.attempts.flatMap((attempt) => [
      attempt.id,
      ...attempt.transforms.map((step) => step.id),
    ]),
    ...draft.finalSteps.map((step) => step.id),
  ]);

/**
 * Find a free id: the prefix followed by the next number.
 *
 * @param prefix - "a" for attempts, "t" for their steps, "f" for final steps.
 * @param used - Ids already used in the workflow.
 * @returns The id.
 */
export const nextItemId = (prefix: string, used: ReadonlySet<string>) => {
  const pattern = new RegExp(`^${prefix}(\\d+)$`);
  const highest = Math.max(
    0,
    ...[...used].map((id) => Number(pattern.exec(id)?.[1] ?? 0)),
  );
  const free = (candidate: number): string =>
    used.has(`${prefix}${candidate}`)
      ? free(candidate + 1)
      : `${prefix}${candidate}`;

  return free(highest + 1);
};

/**
 * Read the steps of an owner.
 *
 * @param draft - Draft of the editor.
 * @param owner - Attempt id, or `null` for the final steps.
 * @returns The steps, empty for an unknown attempt.
 */
export const stepsOf = (
  draft: WorkflowDraft,
  owner: StepOwner,
): readonly Workflow.Transform[] =>
  owner === null
    ? draft.finalSteps
    : (draft.attempts.find((attempt) => attempt.id === owner)?.transforms ??
      []);

/**
 * Tell whether an attempt holds anything a user would lose by removing it.
 *
 * @param attempt - Attempt of the draft.
 * @returns `true` with steps or conditions.
 */
export const isAttemptCustomized = (
  attempt: Workflow.AttemptDefinition,
): boolean =>
  attempt.transforms.length > 0 ||
  attempt.languages !== null ||
  attempt.missingDays !== 0 ||
  attempt.triggers.length !== allTriggers.length;

/**
 * Move an element of a list by one position.
 *
 * @param items - List.
 * @param index - Position of the element.
 * @param direction - -1 up, 1 down.
 * @returns A new list, or the same one when it cannot move.
 */
export const moveItem = <T>(
  items: readonly T[],
  index: number,
  direction: -1 | 1,
): T[] => {
  const target = index + direction;

  if (index < 0 || target < 0 || target >= items.length) {
    return [...items];
  }

  const reordered = [...items];
  [reordered[index], reordered[target]] = [reordered[target], reordered[index]];
  return reordered;
};
