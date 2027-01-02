import {
  Fragment,
  FunctionComponent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Alert,
  Button,
  Grid,
  Group,
  List,
  Stack,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { modals } from "@mantine/modals";
import { faPlus } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useReorderAnimation } from "@/components/forms/ProfileEditor/useReorderAnimation";
import { createLanguageNameResolver } from "@/utilities/languages";
import { summarizeWorkflow } from "@/utilities/workflowSummary";
import AdvancedSettings from "./AdvancedSettings";
import AttemptCard from "./AttemptCard";
import { LanguageOption } from "./StepCard";
import StepList from "./StepList";
import { EditableWorkflowEditorProps } from "./types";
import { useEscapeKey } from "./useEscapeKey";
import { useWorkflowDraft } from "./useWorkflowDraft";
import {
  draftToDefinition,
  isAttemptCustomized,
  StepOwner,
  stepsOf,
} from "./workflowDraft";
import WorkflowSummary from "./WorkflowSummary";
import {
  issueTargetIds,
  serverErrorsToIssues,
  validateWorkflowDraft,
  workflowElementIds,
  WorkflowValidationIssue,
} from "./workflowValidation";
import styles from "./WorkflowEditor.module.scss";

// Keep in sync with the exit animation of the shared editor layout.
const removalDurationMs = 150;

const finalStepTypes: readonly Workflow.TransformType[] = [
  "sync",
  "mods",
  "command",
];

const noIssues: WorkflowValidationIssue[] = [];

// A step whose removal loses something the user wrote.
const isStepCustomized = (step: Workflow.Transform): boolean =>
  (step.type === "command" &&
    step.command !== null &&
    step.command.trim().length > 0) ||
  (step.type === "mods" && step.mods !== null && step.mods.length > 0);

const EditableWorkflowEditor: FunctionComponent<
  EditableWorkflowEditorProps
> = ({
  capabilities,
  isCreating,
  isSaving,
  languages,
  onCancel,
  onDirtyChange,
  onSave,
  serverErrors,
  workflow,
}) => {
  const controller = useWorkflowDraft(workflow);
  const { draft, isDirty } = controller;
  const [isValidationActive, setValidationActive] = useState(false);
  const [submitted, setSubmitted] = useState<Workflow.Definition | null>(null);
  const [isAdvancedOpened, setAdvancedOpened] = useState(false);
  const [exitingAttemptIds, setExitingAttemptIds] = useState<string[]>([]);
  const [initialAttemptIds] = useState(
    () => new Set(draft.attempts.map((attempt) => attempt.id)),
  );
  const [focusRequest, setFocusRequest] = useState(0);
  const pendingFocusRef = useRef<string[] | null>(null);
  const removalTimersRef = useRef<number[]>([]);

  useEffect(
    () => () => {
      for (const timer of removalTimersRef.current) {
        window.clearTimeout(timer);
      }
    },
    [],
  );

  useEffect(() => {
    onDirtyChange(isDirty);
  }, [isDirty, onDirtyChange]);

  // Focus once the change is rendered. The first element found wins.
  const requestFocus = useCallback((ids: string[]) => {
    pendingFocusRef.current = ids;
    setFocusRequest((value) => value + 1);
  }, []);

  useEffect(() => {
    const ids = pendingFocusRef.current;

    if (ids === null) {
      return;
    }

    pendingFocusRef.current = null;

    for (const id of ids) {
      const element = document.getElementById(id);

      if (element) {
        element.focus();
        return;
      }
    }
  }, [focusRequest, draft]);

  const definition = useMemo(() => draftToDefinition(draft), [draft]);

  // Re-validate on every change, but only surface issues once the user has
  // tried to save, so fixed errors clear as they edit.
  const validationIssues = useMemo(() => validateWorkflowDraft(draft), [draft]);
  const serverIssues = useMemo(
    () =>
      submitted === null
        ? noIssues
        : serverErrorsToIssues(serverErrors, submitted, definition),
    [definition, serverErrors, submitted],
  );
  const issues = useMemo(
    () =>
      isValidationActive
        ? [...validationIssues, ...serverIssues]
        : serverIssues,
    [isValidationActive, serverIssues, validationIssues],
  );

  const focusIssue = useCallback(
    (issue: WorkflowValidationIssue | undefined) => {
      if (issue === undefined) {
        return;
      }

      if (issue.field === "tag") {
        setAdvancedOpened(true);
      }

      requestFocus(issueTargetIds(issue));
    },
    [requestFocus],
  );

  // A refused save: open the advanced settings for a tag error, as soon as
  // the new errors are rendered.
  const [handledServerErrors, setHandledServerErrors] = useState(serverErrors);

  if (handledServerErrors !== serverErrors) {
    setHandledServerErrors(serverErrors);

    if (serverIssues.some((issue) => issue.field === "tag")) {
      setAdvancedOpened(true);
    }
  }

  // Read by the effect below, which runs for a new refusal only, not when the
  // draft changes.
  const serverIssuesRef = useRef(serverIssues);

  useEffect(() => {
    serverIssuesRef.current = serverIssues;
  }, [serverIssues]);

  // Then go to the first error.
  useEffect(() => {
    const [first] = serverIssuesRef.current;

    if (serverErrors.length === 0 || first === undefined) {
      return;
    }

    for (const id of issueTargetIds(first)) {
      const element = document.getElementById(id);

      if (element) {
        element.focus();
        return;
      }
    }
  }, [serverErrors]);

  const resolveLanguageName = useMemo(
    () => createLanguageNameResolver(languages),
    [languages],
  );

  const defaultSource = capabilities?.transforms.translate.defaultSource;

  const languageData = useMemo<LanguageOption[]>(() => {
    const referenced = new Set(
      draft.attempts.flatMap((attempt) => [
        ...(attempt.languages ?? []),
        ...attempt.transforms.flatMap((step) =>
          step.type === "translate" && step.from !== null ? [step.from] : [],
        ),
      ]),
    );

    const known = languages.map((language) => ({
      value: language.code2,
      label: language.name,
    }));

    const unavailable = [...referenced]
      .filter((code) => !languages.some((language) => language.code2 === code))
      .map((code) => ({ value: code, label: `${code} (unavailable)` }));

    return [...known, ...unavailable];
  }, [draft.attempts, languages]);

  const summary = useMemo(
    () =>
      summarizeWorkflow(draft, {
        resolveLanguageName,
        defaultSource,
        capabilities,
      }),
    [capabilities, defaultSource, draft, resolveLanguageName],
  );

  const attemptOrderKey = useMemo(
    () => draft.attempts.map((attempt) => attempt.id).join(","),
    [draft.attempts],
  );
  const { capture: captureAttempts, containerRef: attemptsRef } =
    useReorderAnimation(attemptOrderKey, "data-attempt-id");

  const handleSave = useCallback(() => {
    if (isSaving) {
      return;
    }

    setValidationActive(true);

    if (validationIssues.length > 0) {
      focusIssue(validationIssues[0]);
      return;
    }

    setSubmitted(definition);
    onSave(definition);
  }, [definition, focusIssue, isSaving, onSave, validationIssues]);

  const requestCancel = useCallback(() => {
    if (!isDirty) {
      onCancel();
      return;
    }

    modals.openConfirmModal({
      title: "Discard changes?",
      children: (
        <Text size="sm">
          Your changes to this workflow have not been saved.
        </Text>
      ),
      labels: { confirm: "Discard", cancel: "Keep editing" },
      confirmProps: { color: "red" },
      onConfirm: onCancel,
    });
  }, [isDirty, onCancel]);

  useEscapeKey(requestCancel);

  const handleAddAttempt = useCallback(() => {
    const id = controller.addAttempt();
    requestFocus([workflowElementIds.control(id, "source")]);
  }, [controller, requestFocus]);

  const handleMoveAttempt = useCallback(
    (attemptId: string, direction: -1 | 1) => {
      const index = draft.attempts.findIndex(
        (attempt) => attempt.id === attemptId,
      );
      const target = index + direction;

      captureAttempts();
      controller.moveAttempt(attemptId, direction);

      // Its move button is disabled at either end: keep the focus on the card.
      if (target === 0 || target === draft.attempts.length - 1) {
        requestFocus([workflowElementIds.attempt(attemptId)]);
      }
    },
    [captureAttempts, controller, draft.attempts, requestFocus],
  );

  const removeAttempt = useCallback(
    (attemptId: string) => {
      const index = draft.attempts.findIndex(
        (attempt) => attempt.id === attemptId,
      );
      const next = draft.attempts[index + 1] ?? draft.attempts[index - 1];

      // Fade the attempt out, then remove it so the FLIP animation slides the
      // remaining attempts into its place.
      captureAttempts();
      setExitingAttemptIds((ids) => [...ids, attemptId]);

      const timer = window.setTimeout(() => {
        controller.removeAttempt(attemptId);
        setExitingAttemptIds((ids) => ids.filter((id) => id !== attemptId));
        requestFocus([
          next
            ? workflowElementIds.attempt(next.id)
            : workflowElementIds.attempts,
        ]);
      }, removalDurationMs);

      removalTimersRef.current.push(timer);
    },
    [captureAttempts, controller, draft.attempts, requestFocus],
  );

  const requestRemoveAttempt = useCallback(
    (attempt: Workflow.AttemptDefinition, title: string) => {
      if (!isAttemptCustomized(attempt)) {
        removeAttempt(attempt.id);
        return;
      }

      const steps = attempt.transforms.length;

      modals.openConfirmModal({
        title: "Remove attempt?",
        children: (
          <Text size="sm">
            This removes {title}
            {steps > 0
              ? ` and its ${steps} step${steps === 1 ? "" : "s"}`
              : ""}{" "}
            from the workflow. You can still cancel the edit afterwards.
          </Text>
        ),
        labels: { confirm: "Remove", cancel: "Keep" },
        confirmProps: { color: "red" },
        onConfirm: () => removeAttempt(attempt.id),
      });
    },
    [removeAttempt],
  );

  const handleAddStep = useCallback(
    (owner: StepOwner, type: Workflow.TransformType) => {
      const id = controller.addStep(owner, type);
      requestFocus([workflowElementIds.step(id)]);
    },
    [controller, requestFocus],
  );

  const handleMoveStep = useCallback(
    (owner: StepOwner, stepId: string, direction: -1 | 1) => {
      const steps = stepsOf(draft, owner);
      const target = steps.findIndex((step) => step.id === stepId) + direction;

      controller.moveStep(owner, stepId, direction);

      if (target === 0 || target === steps.length - 1) {
        requestFocus([workflowElementIds.step(stepId)]);
      }
    },
    [controller, draft, requestFocus],
  );

  const removeStep = useCallback(
    (owner: StepOwner, stepId: string) => {
      const steps = stepsOf(draft, owner);
      const index = steps.findIndex((step) => step.id === stepId);
      const next = steps[index + 1] ?? steps[index - 1];

      controller.removeStep(owner, stepId);
      requestFocus([
        next
          ? workflowElementIds.step(next.id)
          : owner === null
            ? workflowElementIds.finalSteps
            : workflowElementIds.addStep(owner),
      ]);
    },
    [controller, draft, requestFocus],
  );

  const requestRemoveStep = useCallback(
    (owner: StepOwner, step: Workflow.Transform) => {
      if (!isStepCustomized(step)) {
        removeStep(owner, step.id);
        return;
      }

      modals.openConfirmModal({
        title: "Remove step?",
        children: (
          <Text size="sm">
            This removes the step and what you wrote in it. You can still cancel
            the edit afterwards.
          </Text>
        ),
        labels: { confirm: "Remove", cancel: "Keep" },
        confirmProps: { color: "red" },
        onConfirm: () => removeStep(owner, step.id),
      });
    },
    [removeStep],
  );

  const fieldIssue = (field: WorkflowValidationIssue["field"]) =>
    issues.find((issue) => issue.field === field && issue.itemId === undefined)
      ?.message;
  const workflowIssues = issues.filter((issue) => issue.field === "workflow");

  return (
    <Stack gap="lg" className={styles.editor}>
      <Group
        justify="space-between"
        align="center"
        wrap="wrap"
        gap="sm"
        className={styles.header}
      >
        <Title order={3}>
          {isCreating ? "Create workflow" : "Edit workflow"}
        </Title>
        <Group gap="xs" align="center">
          <Button variant="default" type="button" onClick={requestCancel}>
            Cancel
          </Button>
          <Button
            type="button"
            disabled={!isDirty && !isCreating}
            loading={isSaving}
            onClick={handleSave}
          >
            Save workflow
          </Button>
        </Group>
      </Group>

      <Grid>
        <Grid.Col span={{ base: 12, md: 8 }}>
          <Stack gap="lg">
            {issues.length > 0 && (
              <Alert
                color="danger"
                variant="light"
                role="alert"
                title={`${issues.length} issue${issues.length === 1 ? "" : "s"} to fix`}
              >
                <Stack gap={4}>
                  <Text size="sm">
                    Fix the highlighted fields before saving the workflow.
                  </Text>
                  {workflowIssues.length > 0 && (
                    <List size="sm">
                      {workflowIssues.map((issue) => (
                        <List.Item key={issue.message}>
                          {issue.message}
                        </List.Item>
                      ))}
                    </List>
                  )}
                </Stack>
              </Alert>
            )}

            <TextInput
              id={workflowElementIds.name}
              label="Workflow name"
              placeholder="e.g. Anime"
              autoFocus
              value={draft.name}
              error={fieldIssue("name")}
              onChange={(event) =>
                controller.setName(event.currentTarget.value)
              }
            ></TextInput>

            <section
              className={styles.section}
              aria-labelledby="workflow-attempts-heading"
            >
              <div>
                <Title order={4} id="workflow-attempts-heading">
                  How Bazarr gets a subtitle
                </Title>
                <Text size="sm" c="dimmed">
                  Attempts run in order until one succeeds. Each one gets the
                  subtitle from a source, then runs its own steps.
                </Text>
              </div>
              <div className={styles.requirements} ref={attemptsRef}>
                {draft.attempts.map((attempt, index) => (
                  <Fragment key={attempt.id}>
                    {index > 0 && (
                      <div className={styles.connector} aria-hidden>
                        If it fails, try the next
                      </div>
                    )}
                    <div
                      className={styles.requirementItem}
                      data-entering={
                        initialAttemptIds.has(attempt.id) ? "false" : "true"
                      }
                      data-exiting={
                        exitingAttemptIds.includes(attempt.id)
                          ? "true"
                          : "false"
                      }
                    >
                      <AttemptCard
                        attempt={attempt}
                        index={index}
                        count={draft.attempts.length}
                        readOnly={false}
                        languageData={languageData}
                        resolveLanguageName={resolveLanguageName}
                        defaultSource={defaultSource}
                        capabilities={capabilities}
                        issues={issues}
                        onSourceChange={(source) =>
                          controller.setAttemptSource(attempt.id, source)
                        }
                        onChange={(patch) =>
                          controller.updateAttempt(attempt.id, patch)
                        }
                        onMove={(direction) =>
                          handleMoveAttempt(attempt.id, direction)
                        }
                        onRemove={() =>
                          requestRemoveAttempt(attempt, `Attempt ${index + 1}`)
                        }
                        onAddStep={(type) => handleAddStep(attempt.id, type)}
                        onChangeStep={(step) =>
                          controller.updateStep(attempt.id, step)
                        }
                        onMoveStep={(stepId, direction) =>
                          handleMoveStep(attempt.id, stepId, direction)
                        }
                        onRemoveStep={(step) =>
                          requestRemoveStep(attempt.id, step)
                        }
                      ></AttemptCard>
                    </div>
                  </Fragment>
                ))}
              </div>
              {fieldIssue("attempts") && (
                <Text size="xs" c="var(--mantine-color-error)">
                  {fieldIssue("attempts")}
                </Text>
              )}
              <Button
                id={workflowElementIds.attempts}
                variant="default"
                fullWidth
                className={styles.dashedButton}
                leftSection={<FontAwesomeIcon icon={faPlus} />}
                onClick={handleAddAttempt}
              >
                Add another attempt
              </Button>
              <Text size="sm" c="dimmed">
                If every attempt fails, Bazarr tries again later.
              </Text>
            </section>

            <section
              className={styles.section}
              aria-labelledby="workflow-final-heading"
            >
              <div>
                <Title order={4} id="workflow-final-heading">
                  Once a subtitle is found
                </Title>
                <Text size="sm" c="dimmed">
                  These steps run on the subtitle of the successful attempt, and
                  on a subtitle you pick or upload yourself.
                </Text>
              </div>
              <StepList
                steps={draft.finalSteps}
                readOnly={false}
                addableTypes={finalStepTypes}
                addButtonId={workflowElementIds.finalSteps}
                addLabel="Add final step"
                languageData={languageData}
                resolveLanguageName={resolveLanguageName}
                defaultSource={defaultSource}
                capabilities={capabilities}
                issues={issues}
                onAdd={(type) => handleAddStep(null, type)}
                onChange={(step) => controller.updateStep(null, step)}
                onMove={(stepId, direction) =>
                  handleMoveStep(null, stepId, direction)
                }
                onRemove={(step) => requestRemoveStep(null, step)}
              ></StepList>
              <Text size="sm" c="dimmed">
                Then, always: the subtitle is saved, added to the history,
                notified, and your library and media servers are refreshed.
              </Text>
            </section>

            <AdvancedSettings
              tag={draft.tag}
              tagError={fieldIssue("tag")}
              opened={isAdvancedOpened}
              onOpenedChange={setAdvancedOpened}
              onTagChange={controller.setTag}
            ></AdvancedSettings>
          </Stack>
        </Grid.Col>

        <Grid.Col span={{ base: 12, md: 4 }}>
          <div className={styles.summaryPanel}>
            <WorkflowSummary summary={summary}></WorkflowSummary>
          </div>
        </Grid.Col>
      </Grid>
    </Stack>
  );
};

export default EditableWorkflowEditor;
