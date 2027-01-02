import { FunctionComponent, useMemo, useRef } from "react";
import { Link } from "react-router";
import {
  Alert,
  Anchor,
  Badge,
  Checkbox,
  Code,
  Group,
  SegmentedControl,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  Textarea,
} from "@mantine/core";
import {
  faArrowDown,
  faArrowUp,
  faTrash,
  faTriangleExclamation,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useSystemSettings } from "@/apis/hooks";
import { Action } from "@/components";
import { colorOptions } from "@/pages/Settings/SubtitleProcessing/options";
import { LanguageNameResolver } from "@/utilities/languages";
import {
  describeKeepSource,
  describeStep,
  scoreConditionBadge,
  SettingLink,
  stepLabels,
  translationSourceName,
} from "@/utilities/workflowSummary";
import {
  isColor,
  modLabel,
  modOptions,
  toggledMods,
  withColor,
  withToggles,
} from "./mods";
import ScoreConditionFields from "./ScoreConditionFields";
import {
  workflowElementIds,
  WorkflowValidationIssue,
} from "./workflowValidation";
import styles from "./WorkflowEditor.module.scss";

export interface LanguageOption {
  value: string;
  label: string;
}

export interface StepCardProps {
  step: Workflow.Transform;
  index: number;
  count: number;
  // "Attempt 1 step 2" or "Final step 1".
  title: string;
  isFinal: boolean;
  // Source of the attempt holding the step.
  attemptSource?: Workflow.SourceType;
  readOnly: boolean;
  languageData: readonly LanguageOption[];
  resolveLanguageName: LanguageNameResolver;
  defaultSource: string | null | undefined;
  warning: string | null;
  issues: readonly WorkflowValidationIssue[];
  // Why the step cannot be removed, if it cannot.
  removeBlocker?: string;
  links?: readonly SettingLink[];
  onChange: (step: Workflow.Transform) => void;
  onMove: (direction: -1 | 1) => void;
  onRemove: () => void;
}

const defaultSourceValue = "__default";

const requiredDescription = (isFinal: boolean): string =>
  isFinal
    ? "If this step fails, the subtitle is removed and the next attempt is tried. Ignored for a subtitle you pick or upload yourself."
    : "If this step fails, the files of the attempt are removed and the next attempt is tried.";

const StepCard: FunctionComponent<StepCardProps> = ({
  attemptSource,
  count,
  defaultSource,
  index,
  isFinal,
  issues,
  languageData,
  links = [],
  onChange,
  onMove,
  onRemove,
  readOnly,
  removeBlocker,
  resolveLanguageName,
  step,
  title,
  warning,
}) => {
  const { data: settings } = useSystemSettings();
  // Kept while the command of the settings is chosen, to give it back.
  const typedCommandRef = useRef("");
  const issueFor = (control: WorkflowValidationIssue["control"]) =>
    issues.find((issue) => issue.control === control)?.message;
  const otherIssues = issues.filter(
    (issue) =>
      issue.control === undefined ||
      !["episode", "movie", "command", "mods"].includes(issue.control),
  );

  const translateData = useMemo(() => {
    const defaultName = defaultSource
      ? resolveLanguageName(defaultSource)
      : "not set";
    const options = [
      {
        value: defaultSourceValue,
        label: `Default source language (${defaultName})`,
      },
      ...languageData,
    ];

    if (
      step.type === "translate" &&
      step.from !== null &&
      !languageData.some((option) => option.value === step.from)
    ) {
      options.push({ value: step.from, label: `${step.from} (unavailable)` });
    }

    return options;
  }, [defaultSource, languageData, resolveLanguageName, step]);

  const badge = scoreConditionBadge(step.maxScore);
  const label = stepLabels[step.type];

  const renderOptions = () => {
    switch (step.type) {
      case "translate": {
        const sourceName = translationSourceName(
          step,
          resolveLanguageName,
          defaultSource,
        );
        const keepText = describeKeepSource(
          step,
          attemptSource ?? "providers",
          sourceName,
        );

        if (readOnly) {
          return (
            <Stack gap={2}>
              <Text size="sm">
                From{" "}
                {step.from === null
                  ? `the default source language (${defaultSource ? resolveLanguageName(defaultSource) : "not set"})`
                  : sourceName}
                .
              </Text>
              <Text size="sm" c="dimmed">
                {keepText}
              </Text>
            </Stack>
          );
        }

        return (
          <Stack gap="xs">
            <Select
              id={workflowElementIds.control(step.id, "from")}
              label="Translate from"
              aria-label={`${title} source language`}
              searchable
              allowDeselect={false}
              data={translateData}
              value={step.from ?? defaultSourceValue}
              error={issueFor("from")}
              onChange={(value) =>
                onChange({
                  ...step,
                  from:
                    value === null || value === defaultSourceValue
                      ? null
                      : value,
                })
              }
            ></Select>
            <Text size="xs" c="dimmed">
              The source subtitle is searched in this language, then translated.
              The default source language is set in the translation settings.
            </Text>
            {attemptSource === "existing" ? (
              <Text size="xs" c="dimmed">
                {keepText}
              </Text>
            ) : (
              <Switch
                id={workflowElementIds.control(step.id, "keepSource")}
                label="Keep the source subtitle"
                aria-label={`${title} keep the source subtitle`}
                description={keepText}
                checked={step.keepSource}
                onChange={(event) =>
                  onChange({ ...step, keepSource: event.currentTarget.checked })
                }
              ></Switch>
            )}
          </Stack>
        );
      }
      case "mods": {
        const mods = step.mods;
        const colorValue = mods?.find(isColor) ?? null;

        if (readOnly) {
          return (
            <Text size="sm" c="dimmed">
              {mods === null
                ? "Uses the modifications selected in the settings."
                : `Applies: ${mods.map(modLabel).join(", ")}.`}
            </Text>
          );
        }

        return (
          <Stack gap="xs">
            <SegmentedControl
              size="sm"
              aria-label={`${title} modifications`}
              data={[
                { value: "settings", label: "As in the settings" },
                { value: "custom", label: "Choose here" },
              ]}
              value={mods === null ? "settings" : "custom"}
              onChange={(value) =>
                onChange({ ...step, mods: value === "settings" ? null : [] })
              }
            ></SegmentedControl>
            {mods === null ? (
              <Text size="xs" c="dimmed">
                Uses the modifications selected in the subtitle processing
                settings.
              </Text>
            ) : (
              <div
                id={workflowElementIds.control(step.id, "mods")}
                tabIndex={-1}
              >
                <Stack gap="xs">
                  <Checkbox.Group
                    label="Modifications"
                    value={mods.filter((mod) => toggledMods.has(mod))}
                    error={issueFor("mods")}
                    onChange={(values) =>
                      onChange({ ...step, mods: withToggles(mods, values) })
                    }
                  >
                    <SimpleGrid cols={{ base: 1, xs: 2 }} spacing={6} mt={4}>
                      {modOptions.map((option) => (
                        <Checkbox
                          key={option.value}
                          value={option.value}
                          label={option.label}
                        ></Checkbox>
                      ))}
                    </SimpleGrid>
                  </Checkbox.Group>
                  <Select
                    label="Color"
                    placeholder="No color"
                    clearable
                    data={colorOptions}
                    value={colorValue}
                    onChange={(value) =>
                      onChange({ ...step, mods: withColor(mods, value) })
                    }
                  ></Select>
                </Stack>
              </div>
            )}
          </Stack>
        );
      }
      case "command": {
        const command = step.command;

        if (readOnly) {
          return command === null ? (
            <Text size="sm" c="dimmed">
              Runs the command of the settings.
            </Text>
          ) : (
            <Code block className={styles.commandText}>
              {command || "No command is set."}
            </Code>
          );
        }

        const settingsLink = (
          <Anchor
            component={Link}
            to="/settings/subtitles/processing"
            size="xs"
          >
            custom post-processing settings
          </Anchor>
        );

        return (
          <Stack gap="xs">
            <SegmentedControl
              size="sm"
              aria-label={`${title} command source`}
              data={[
                { value: "settings", label: "As in the settings" },
                { value: "custom", label: "Write here" },
              ]}
              value={command === null ? "settings" : "custom"}
              onChange={(value) => {
                if (value === "settings") {
                  typedCommandRef.current = command ?? "";
                }

                onChange({
                  ...step,
                  command:
                    value === "settings" ? null : typedCommandRef.current,
                });
              }}
            ></SegmentedControl>
            {command === null ? (
              <Text size="xs" c="dimmed">
                Uses the command of the {settingsLink}. It runs even when custom
                post-processing is turned off.
              </Text>
            ) : (
              <Textarea
                id={workflowElementIds.control(step.id, "command")}
                label="Command"
                aria-label={`${title} command`}
                autosize
                minRows={2}
                classNames={{ input: styles.command }}
                value={command}
                error={issueFor("command")}
                description={
                  <>
                    Runs even when custom post-processing is turned off. Its
                    variables, such as {"{{subtitles}}"}, are listed in the{" "}
                    {settingsLink}.
                  </>
                }
                onChange={(event) =>
                  onChange({ ...step, command: event.currentTarget.value })
                }
              ></Textarea>
            )}
          </Stack>
        );
      }
      case "sync":
        return null;
    }
  };

  return (
    <div
      className={styles.step}
      id={readOnly ? undefined : workflowElementIds.step(step.id)}
      tabIndex={readOnly ? undefined : -1}
      data-step-id={step.id}
      role="group"
      aria-label={`${title}: ${label}`}
    >
      <Stack gap="xs">
        <Group justify="space-between" align="center" wrap="wrap" gap="xs">
          <Group gap="xs" align="center" wrap="wrap">
            <span className={styles.stepNumber} aria-hidden>
              {index + 1}
            </span>
            <Text fw={600} size="sm">
              {label}
            </Text>
            {step.required && step.type !== "translate" && (
              <Badge size="sm" variant="light" color="warning">
                Required
              </Badge>
            )}
            {badge && (
              <Badge size="sm" variant="light" color="info">
                {badge}
              </Badge>
            )}
          </Group>
          {!readOnly && (
            <Group gap={4}>
              <Action
                label={`Move ${title} up`}
                icon={faArrowUp}
                className={styles.touchAction}
                disabled={index === 0}
                onClick={() => onMove(-1)}
              ></Action>
              <Action
                label={`Move ${title} down`}
                icon={faArrowDown}
                className={styles.touchAction}
                disabled={index === count - 1}
                onClick={() => onMove(1)}
              ></Action>
              <Action
                label={
                  removeBlocker
                    ? `${title}: ${removeBlocker}`
                    : `Remove ${title}`
                }
                icon={faTrash}
                c={removeBlocker ? undefined : "danger"}
                className={styles.touchAction}
                disabled={removeBlocker !== undefined}
                onClick={onRemove}
              ></Action>
            </Group>
          )}
        </Group>

        <Text size="sm" c="dimmed">
          {describeStep(
            step,
            resolveLanguageName,
            defaultSource,
            settings?.subsync,
          )}
        </Text>

        {warning && (
          <Alert
            variant="light"
            color="warning"
            p="xs"
            icon={<FontAwesomeIcon icon={faTriangleExclamation} />}
          >
            <Text size="sm">{warning}</Text>
          </Alert>
        )}

        {renderOptions()}

        {step.type === "translate" ? (
          <Text size="xs" c="dimmed">
            A failed translation always fails the attempt.
          </Text>
        ) : (
          <>
            <ScoreConditionFields
              stepId={step.id}
              title={title}
              condition={step.maxScore}
              readOnly={readOnly}
              episodeError={issueFor("episode")}
              movieError={issueFor("movie")}
              onChange={(maxScore) => onChange({ ...step, maxScore })}
            ></ScoreConditionFields>
            {readOnly ? (
              step.required && (
                <Text size="sm" c="dimmed">
                  Required. {requiredDescription(isFinal)}
                </Text>
              )
            ) : (
              <Switch
                id={workflowElementIds.control(step.id, "required")}
                label="Required"
                aria-label={`${title} required`}
                description={requiredDescription(isFinal)}
                checked={step.required}
                onChange={(event) =>
                  onChange({ ...step, required: event.currentTarget.checked })
                }
              ></Switch>
            )}
          </>
        )}

        {links.length > 0 && (
          <Text size="xs">
            Controlled by{" "}
            {links.map((link, position) => (
              <span key={link.to + link.label}>
                {position > 0 && ", "}
                <Anchor component={Link} to={link.to} size="xs">
                  {link.label}
                </Anchor>
              </span>
            ))}
            .
          </Text>
        )}

        {otherIssues.map((issue) => (
          <Text key={issue.message} size="xs" c="var(--mantine-color-error)">
            {issue.message}
          </Text>
        ))}
      </Stack>
    </div>
  );
};

export default StepCard;
