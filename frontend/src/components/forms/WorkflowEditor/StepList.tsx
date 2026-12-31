import { FunctionComponent, useMemo, useState } from "react";
import { Button, Menu, Stack, Text } from "@mantine/core";
import { faPlus } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useReorderAnimation } from "@/components/forms/ProfileEditor/useReorderAnimation";
import { LanguageNameResolver } from "@/utilities/languages";
import {
  SettingLink,
  stepLabels,
  stepWarning,
} from "@/utilities/workflowSummary";
import StepCard, { LanguageOption } from "./StepCard";
import { WorkflowValidationIssue } from "./workflowValidation";
import styles from "./WorkflowEditor.module.scss";

export interface StepListProps {
  steps: readonly Workflow.Transform[];
  // "Attempt 1" for the steps of an attempt, absent for the final steps.
  attemptTitle?: string;
  attemptSource?: Workflow.SourceType;
  readOnly: boolean;
  // Types the "Add" menu offers, empty to hide it.
  addableTypes: readonly Workflow.TransformType[];
  addButtonId: string;
  addLabel: string;
  languageData: readonly LanguageOption[];
  resolveLanguageName: LanguageNameResolver;
  defaultSource: string | null | undefined;
  capabilities?: Workflow.Capabilities;
  issues: readonly WorkflowValidationIssue[];
  linksFor?: (step: Workflow.Transform) => readonly SettingLink[];
  onAdd: (type: Workflow.TransformType) => void;
  onChange: (step: Workflow.Transform) => void;
  onMove: (stepId: string, direction: -1 | 1) => void;
  onRemove: (step: Workflow.Transform) => void;
}

const addDescriptions: Record<Workflow.TransformType, string> = {
  translate: "Translate the subtitle from another language.",
  sync: "Realign the timing with the audio track.",
  mods: "Apply subtitle modifications.",
  command: "Run a command on the file.",
};

const StepList: FunctionComponent<StepListProps> = ({
  addButtonId,
  addLabel,
  addableTypes,
  attemptSource,
  attemptTitle,
  capabilities,
  defaultSource,
  issues,
  languageData,
  linksFor,
  onAdd,
  onChange,
  onMove,
  onRemove,
  readOnly,
  resolveLanguageName,
  steps,
}) => {
  const [initialIds] = useState(() => new Set(steps.map((step) => step.id)));
  const orderKey = useMemo(
    () => steps.map((step) => step.id).join(","),
    [steps],
  );
  const { capture, containerRef } = useReorderAnimation(
    orderKey,
    "data-step-id",
  );

  const isFinal = attemptTitle === undefined;

  return (
    <Stack gap="xs">
      {steps.length > 0 && (
        <div className={styles.steps} ref={containerRef}>
          {steps.map((step, index) => {
            const title = isFinal
              ? `Final step ${index + 1}`
              : `${attemptTitle} step ${index + 1}`;

            return (
              <div
                key={step.id}
                className={styles.requirementItem}
                data-entering={initialIds.has(step.id) ? "false" : "true"}
              >
                <StepCard
                  step={step}
                  index={index}
                  count={steps.length}
                  title={title}
                  isFinal={isFinal}
                  attemptSource={attemptSource}
                  readOnly={readOnly}
                  languageData={languageData}
                  resolveLanguageName={resolveLanguageName}
                  defaultSource={defaultSource}
                  warning={readOnly ? null : stepWarning(step, capabilities)}
                  issues={issues.filter((issue) => issue.itemId === step.id)}
                  removeBlocker={
                    step.type === "translate" && attemptSource === "existing"
                      ? "Existing subtitles must be translated"
                      : undefined
                  }
                  links={linksFor?.(step)}
                  onChange={onChange}
                  onMove={(direction) => {
                    capture();
                    onMove(step.id, direction);
                  }}
                  onRemove={() => {
                    capture();
                    onRemove(step);
                  }}
                ></StepCard>
              </div>
            );
          })}
        </div>
      )}

      {!readOnly && addableTypes.length > 0 && (
        <Menu id={addButtonId} position="bottom-start" withinPortal>
          <Menu.Target>
            <Button
              variant="default"
              size="xs"
              className={`${styles.addButton} ${styles.dashedButton}`}
              leftSection={<FontAwesomeIcon icon={faPlus} />}
            >
              {addLabel}
            </Button>
          </Menu.Target>
          <Menu.Dropdown>
            {addableTypes.map((type) => (
              <Menu.Item key={type} onClick={() => onAdd(type)}>
                <Text size="sm">{stepLabels[type]}</Text>
                <Text size="xs" c="dimmed">
                  {addDescriptions[type]}
                </Text>
              </Menu.Item>
            ))}
          </Menu.Dropdown>
        </Menu>
      )}
    </Stack>
  );
};

export default StepList;
