import { get, isEqual } from "lodash";
import { translateStepOf } from "@/utilities/workflowSummary";
import { WorkflowDraft } from "./workflowDraft";

// Inputs of an attempt or step an issue can point to.
export type WorkflowControl =
  | "source"
  | "languages"
  | "triggers"
  | "missingDays"
  | "transforms"
  | "from"
  | "keepSource"
  | "mods"
  | "command"
  | "episode"
  | "movie"
  | "operator"
  | "required";

export interface WorkflowValidationIssue {
  field: "workflow" | "name" | "tag" | "attempts" | "finalSteps";
  // Attempt or step the issue belongs to.
  itemId?: string;
  control?: WorkflowControl;
  message: string;
}

// Same rule as the languages profiles: the tags of Sonarr and Radarr.
const tagPattern = /^[a-z_0-9-]+$/;
// The default workflow owns this name.
const defaultWorkflowName = "Default workflow";

export const workflowElementIds = {
  name: "workflow-name",
  tag: "workflow-tag",
  attempts: "workflow-add-attempt",
  finalSteps: "workflow-add-final-step",
  attempt: (id: string) => `workflow-attempt-${id}`,
  step: (id: string) => `workflow-step-${id}`,
  addStep: (attemptId: string) => `workflow-attempt-${attemptId}-add-step`,
  control: (itemId: string, control: WorkflowControl) =>
    `workflow-item-${itemId}-${control}`,
};

/**
 * Find the element to focus for an issue: its input, else its card, else the
 * field.
 *
 * @param issue - Issue to show.
 * @returns The element id.
 */
export const issueTargetIds = (issue: WorkflowValidationIssue): string[] => {
  const ids: string[] = [];

  if (issue.itemId !== undefined) {
    if (issue.control !== undefined) {
      ids.push(workflowElementIds.control(issue.itemId, issue.control));
    }

    ids.push(
      workflowElementIds.attempt(issue.itemId),
      workflowElementIds.step(issue.itemId),
    );
  }

  if (issue.field === "name" || issue.field === "tag") {
    ids.push(workflowElementIds[issue.field]);
  } else if (issue.field === "attempts" || issue.field === "finalSteps") {
    ids.push(workflowElementIds[issue.field]);
  }

  return ids;
};

const isWholeNumber = (value: number) =>
  Number.isInteger(value) && Number.isFinite(value);

const validateStep = (
  step: Workflow.Transform,
  field: "attempts" | "finalSteps",
): WorkflowValidationIssue[] => {
  const issues: WorkflowValidationIssue[] = [];
  const itemId = step.id;

  for (const control of ["episode", "movie"] as const) {
    const value = step.maxScore[control];

    if (value !== null && (!isWholeNumber(value) || value < 0 || value > 100)) {
      issues.push({
        field,
        itemId,
        control,
        message: "Enter a whole number between 0 and 100, or leave it empty.",
      });
    }
  }

  if (
    step.type === "command" &&
    step.command !== null &&
    step.command.trim().length === 0
  ) {
    issues.push({
      field,
      itemId,
      control: "command",
      message: "Write the command to run, or use the one of the settings.",
    });
  }

  if (step.type === "mods" && step.mods !== null && step.mods.length === 0) {
    issues.push({
      field,
      itemId,
      control: "mods",
      message:
        "Choose at least one modification, or use those of the settings.",
    });
  }

  if (field === "finalSteps" && step.type === "translate") {
    issues.push({
      field,
      itemId,
      message: "A translation can only be a step of an attempt.",
    });
  }

  return issues;
};

/**
 * Check a draft with the rules of the API, so that most refusals are shown
 * before saving.
 *
 * @param draft - Draft of the editor.
 * @returns The issues, in the order of the editor.
 */
export const validateWorkflowDraft = (
  draft: WorkflowDraft,
): WorkflowValidationIssue[] => {
  const issues: WorkflowValidationIssue[] = [];
  const name = draft.name.trim();

  if (name.length === 0) {
    issues.push({ field: "name", message: "Give this workflow a name." });
  } else if (name === defaultWorkflowName) {
    issues.push({
      field: "name",
      message: "This name belongs to the default workflow.",
    });
  }

  if (draft.tag && !tagPattern.test(draft.tag)) {
    issues.push({
      field: "tag",
      message:
        "Tags allow lowercase letters, numbers, underscores and hyphens only.",
    });
  }

  if (draft.attempts.length === 0) {
    issues.push({ field: "attempts", message: "Add at least one attempt." });
  }

  for (const attempt of draft.attempts) {
    const itemId = attempt.id;

    if (attempt.languages !== null && attempt.languages.length === 0) {
      issues.push({
        field: "attempts",
        itemId,
        control: "languages",
        message: "Choose at least one language, or use it for all languages.",
      });
    }

    if (attempt.triggers.length === 0) {
      issues.push({
        field: "attempts",
        itemId,
        control: "triggers",
        message: "Choose at least one kind of search.",
      });
    }

    if (!isWholeNumber(attempt.missingDays) || attempt.missingDays < 0) {
      issues.push({
        field: "attempts",
        itemId,
        control: "missingDays",
        message: "Enter a number of days, 0 or more.",
      });
    }

    const translations = attempt.transforms.filter(
      (step) => step.type === "translate",
    );

    if (translations.length > 1) {
      issues.push({
        field: "attempts",
        itemId,
        control: "transforms",
        message: "An attempt can only translate once.",
      });
    }

    if (attempt.source === "existing" && !translateStepOf(attempt)) {
      issues.push({
        field: "attempts",
        itemId,
        control: "transforms",
        message: "Existing subtitles must be translated.",
      });
    }

    for (const step of attempt.transforms) {
      issues.push(...validateStep(step, "attempts"));
    }
  }

  for (const step of draft.finalSteps) {
    issues.push(...validateStep(step, "finalSteps"));
  }

  return issues;
};

// Keys of the API that name an input of the editor.
const controlsByKey: Record<string, WorkflowControl> = {
  source: "source",
  languages: "languages",
  triggers: "triggers",
  missingDays: "missingDays",
  transforms: "transforms",
  from: "from",
  keepSource: "keepSource",
  mods: "mods",
  command: "command",
  episode: "episode",
  movie: "movie",
  operator: "operator",
  required: "required",
};

interface LocatedItem {
  itemId: string;
  // Path of the item in the definition.
  itemPath: (string | number)[];
}

// The innermost attempt or step of a path.
const locateItem = (
  definition: Workflow.Definition,
  path: readonly (string | number)[],
): LocatedItem | null => {
  const [section, index, nested, nestedIndex] = path;

  if (section === "attempts" && typeof index === "number") {
    const attempt = definition.attempts[index];

    if (attempt === undefined) {
      return null;
    }

    if (nested === "transforms" && typeof nestedIndex === "number") {
      const step = attempt.transforms[nestedIndex];

      return step === undefined
        ? null
        : { itemId: step.id, itemPath: path.slice(0, 4) };
    }

    return { itemId: attempt.id, itemPath: path.slice(0, 2) };
  }

  if (section === "finalSteps" && typeof index === "number") {
    const step = definition.finalSteps[index];

    return step === undefined
      ? null
      : { itemId: step.id, itemPath: path.slice(0, 2) };
  }

  return null;
};

// Find an attempt or step by id.
const findItem = (
  definition: Workflow.Definition,
  itemId: string,
): object | undefined => {
  for (const attempt of definition.attempts) {
    if (attempt.id === itemId) {
      return attempt;
    }

    const step = attempt.transforms.find((value) => value.id === itemId);

    if (step) {
      return step;
    }
  }

  return definition.finalSteps.find((step) => step.id === itemId);
};

/**
 * Turn the errors of a refused save into issues of the current draft. An
 * error whose field was changed since that save is left out: the user is
 * fixing it. Errors are matched to attempts and steps by id, so moving them
 * keeps their errors.
 *
 * @param errors - Errors sent by the API.
 * @param submitted - Definition that was refused.
 * @param current - Definition of the current draft.
 * @returns The issues still relevant.
 */
export const serverErrorsToIssues = (
  errors: readonly Workflow.ValidationError[],
  submitted: Workflow.Definition,
  current: Workflow.Definition,
): WorkflowValidationIssue[] => {
  const issues: WorkflowValidationIssue[] = [];

  for (const error of errors) {
    const { message, path } = error;
    const [section] = path;

    if (section === "name" || section === "tag") {
      if (isEqual(get(submitted, path), get(current, path))) {
        issues.push({ field: section, message });
      }
      continue;
    }

    if (section !== "attempts" && section !== "finalSteps") {
      issues.push({ field: "workflow", message });
      continue;
    }

    const located = locateItem(submitted, path);
    const itemId = error.itemId ?? located?.itemId;

    if (itemId === undefined || located === null) {
      // The whole list is at fault, for example no attempt.
      if (path.length === 1 && isEqual(submitted[section], current[section])) {
        issues.push({ field: section, message });
      } else if (path.length !== 1) {
        issues.push({ field: "workflow", message });
      }
      continue;
    }

    const before = findItem(submitted, itemId);
    const after = findItem(current, itemId);

    if (after === undefined) {
      // Removed since.
      continue;
    }

    const rest = path.slice(located.itemPath.length);

    if (
      !isEqual(
        rest.length === 0 ? before : get(before, rest),
        rest.length === 0 ? after : get(after, rest),
      )
    ) {
      continue;
    }

    const key = [...rest].reverse().find((part) => typeof part === "string");
    const control = key === undefined ? undefined : controlsByKey[key];

    issues.push({ field: section, itemId, control, message });
  }

  return issues;
};
