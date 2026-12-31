import { useCallback, useMemo, useRef, useState } from "react";
import { isEqual } from "lodash";
import { translateStepOf } from "@/utilities/workflowSummary";
import {
  collectIds,
  createAttempt,
  createStep,
  moveItem,
  nextItemId,
  StepOwner,
  toWorkflowDraft,
  WorkflowDraft,
} from "./workflowDraft";

export interface WorkflowDraftController {
  draft: WorkflowDraft;
  isDirty: boolean;
  setName: (name: string) => void;
  setTag: (tag: string | null) => void;
  // Returns the id of the new attempt.
  addAttempt: () => string;
  removeAttempt: (attemptId: string) => void;
  moveAttempt: (attemptId: string, direction: -1 | 1) => void;
  updateAttempt: (
    attemptId: string,
    patch: Partial<
      Pick<Workflow.AttemptDefinition, "languages" | "triggers" | "missingDays">
    >,
  ) => void;
  setAttemptSource: (attemptId: string, source: Workflow.SourceType) => void;
  // Returns the id of the new step.
  addStep: (owner: StepOwner, type: Workflow.TransformType) => string;
  updateStep: (owner: StepOwner, step: Workflow.Transform) => void;
  removeStep: (owner: StepOwner, stepId: string) => void;
  moveStep: (owner: StepOwner, stepId: string, direction: -1 | 1) => void;
}

const mapAttempt = (
  draft: WorkflowDraft,
  attemptId: string,
  update: (attempt: Workflow.AttemptDefinition) => Workflow.AttemptDefinition,
): WorkflowDraft => ({
  ...draft,
  attempts: draft.attempts.map((attempt) =>
    attempt.id === attemptId ? update(attempt) : attempt,
  ),
});

// Apply a change to the steps of an attempt or to the final steps. A
// translation never becomes a final step.
const mapSteps = (
  draft: WorkflowDraft,
  owner: StepOwner,
  update: (steps: Workflow.Transform[]) => Workflow.Transform[],
): WorkflowDraft => {
  if (owner === null) {
    return {
      ...draft,
      finalSteps: update(draft.finalSteps).filter(
        (step): step is Workflow.FinalStep => step.type !== "translate",
      ),
    };
  }

  return mapAttempt(draft, owner, (attempt) => ({
    ...attempt,
    transforms: update(attempt.transforms),
  }));
};

/**
 * Hold the draft of the workflow editor and the operations on it.
 *
 * @param workflow - Initial value; later changes are ignored.
 * @returns The draft, whether it differs from the initial value, and the
 *   operations.
 */
export const useWorkflowDraft = (
  workflow: Workflow.Definition | Workflow.Item,
): WorkflowDraftController => {
  const [baseline] = useState<WorkflowDraft>(() => toWorkflowDraft(workflow));
  const [draft, setDraft] = useState<WorkflowDraft>(() =>
    toWorkflowDraft(workflow),
  );
  // Every change goes through it, so ids are chosen from the latest draft,
  // also between two renders.
  const draftRef = useRef(draft);

  const isDirty = useMemo(() => !isEqual(draft, baseline), [draft, baseline]);

  const update = useCallback(
    (updater: (current: WorkflowDraft) => WorkflowDraft) => {
      draftRef.current = updater(draftRef.current);
      setDraft(draftRef.current);
    },
    [],
  );

  const setName = useCallback(
    (name: string) => update((current) => ({ ...current, name })),
    [update],
  );

  const setTag = useCallback(
    (tag: string | null) => update((current) => ({ ...current, tag })),
    [update],
  );

  const addAttempt = useCallback(() => {
    const id = nextItemId("a", collectIds(draftRef.current));

    update((current) => ({
      ...current,
      attempts: [...current.attempts, createAttempt(id)],
    }));

    return id;
  }, [update]);

  const removeAttempt = useCallback(
    (attemptId: string) =>
      update((current) => ({
        ...current,
        attempts: current.attempts.filter(
          (attempt) => attempt.id !== attemptId,
        ),
      })),
    [update],
  );

  const moveAttempt = useCallback(
    (attemptId: string, direction: -1 | 1) =>
      update((current) => ({
        ...current,
        attempts: moveItem(
          current.attempts,
          current.attempts.findIndex((attempt) => attempt.id === attemptId),
          direction,
        ),
      })),
    [update],
  );

  const updateAttempt = useCallback<WorkflowDraftController["updateAttempt"]>(
    (attemptId, patch) =>
      update((current) =>
        mapAttempt(current, attemptId, (attempt) => ({ ...attempt, ...patch })),
      ),
    [update],
  );

  const setAttemptSource = useCallback(
    (attemptId: string, source: Workflow.SourceType) => {
      // An existing subtitle is always translated: give it its translation.
      const stepId = nextItemId("t", collectIds(draftRef.current));

      update((current) =>
        mapAttempt(current, attemptId, (attempt) => ({
          ...attempt,
          source,
          transforms:
            source === "existing" && !translateStepOf(attempt)
              ? [createStep(stepId, "translate"), ...attempt.transforms]
              : attempt.transforms,
        })),
      );
    },
    [update],
  );

  const addStep = useCallback(
    (owner: StepOwner, type: Workflow.TransformType) => {
      const id = nextItemId(
        owner === null ? "f" : "t",
        collectIds(draftRef.current),
      );

      update((current) =>
        mapSteps(current, owner, (steps) => [...steps, createStep(id, type)]),
      );

      return id;
    },
    [update],
  );

  const updateStep = useCallback(
    (owner: StepOwner, next: Workflow.Transform) =>
      update((current) =>
        mapSteps(current, owner, (steps) =>
          steps.map((step) => (step.id === next.id ? next : step)),
        ),
      ),
    [update],
  );

  const removeStep = useCallback(
    (owner: StepOwner, stepId: string) =>
      update((current) =>
        mapSteps(current, owner, (steps) =>
          steps.filter((step) => step.id !== stepId),
        ),
      ),
    [update],
  );

  const moveStep = useCallback(
    (owner: StepOwner, stepId: string, direction: -1 | 1) =>
      update((current) =>
        mapSteps(current, owner, (steps) =>
          moveItem(
            steps,
            steps.findIndex((step) => step.id === stepId),
            direction,
          ),
        ),
      ),
    [update],
  );

  return useMemo(
    () => ({
      draft,
      isDirty,
      setName,
      setTag,
      addAttempt,
      removeAttempt,
      moveAttempt,
      updateAttempt,
      setAttemptSource,
      addStep,
      updateStep,
      removeStep,
      moveStep,
    }),
    [
      draft,
      isDirty,
      setName,
      setTag,
      addAttempt,
      removeAttempt,
      moveAttempt,
      updateAttempt,
      setAttemptSource,
      addStep,
      updateStep,
      removeStep,
      moveStep,
    ],
  );
};
