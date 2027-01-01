import { FunctionComponent } from "react";
import { Link } from "react-router";
import {
  Alert,
  Anchor,
  Badge,
  Card,
  Checkbox,
  Group,
  List,
  MultiSelect,
  NumberInput,
  SegmentedControl,
  Select,
  Stack,
  Text,
} from "@mantine/core";
import {
  faArrowDown,
  faArrowUp,
  faTrash,
  faTriangleExclamation,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { Action } from "@/components";
import { LanguageNameResolver } from "@/utilities/languages";
import {
  allTriggers,
  attemptConditionBadges,
  defaultProvidersDescription,
  describeAttemptConditions,
  DescribedAttempt,
  SettingLink,
  sourceDescriptions,
  sourceLabels,
  sourceWarning,
  translateStepOf,
  triggerLabels,
} from "@/utilities/workflowSummary";
import { LanguageOption } from "./StepCard";
import StepList from "./StepList";
import {
  workflowElementIds,
  WorkflowValidationIssue,
} from "./workflowValidation";
import styles from "./WorkflowEditor.module.scss";

export interface AttemptCardProps {
  attempt: DescribedAttempt;
  index: number;
  count: number;
  readOnly: boolean;
  languageData: readonly LanguageOption[];
  resolveLanguageName: LanguageNameResolver;
  defaultSource: string | null | undefined;
  capabilities?: Workflow.Capabilities;
  // Issues of the attempt and of its steps.
  issues: readonly WorkflowValidationIssue[];
  // Read-only view: rules the definition does not show, and setting links.
  rules?: readonly string[];
  sourceLinks?: readonly SettingLink[];
  stepLinks?: (step: Workflow.Transform) => readonly SettingLink[];
  onSourceChange: (source: Workflow.SourceType) => void;
  onChange: (
    patch: Partial<
      Pick<Workflow.AttemptDefinition, "languages" | "triggers" | "missingDays">
    >,
  ) => void;
  onMove: (direction: -1 | 1) => void;
  onRemove: () => void;
  onAddStep: (type: Workflow.TransformType) => void;
  onChangeStep: (step: Workflow.Transform) => void;
  onMoveStep: (stepId: string, direction: -1 | 1) => void;
  onRemoveStep: (step: Workflow.Transform) => void;
}

const sourceOptions = (Object.keys(sourceLabels) as Workflow.SourceType[]).map(
  (value) => ({ value, label: sourceLabels[value] }),
);

const attemptStepTypes: readonly Workflow.TransformType[] = [
  "translate",
  "sync",
  "mods",
  "command",
];

const AttemptCard: FunctionComponent<AttemptCardProps> = ({
  attempt,
  capabilities,
  count,
  defaultSource,
  index,
  issues,
  languageData,
  onAddStep,
  onChange,
  onChangeStep,
  onMove,
  onMoveStep,
  onRemove,
  onRemoveStep,
  onSourceChange,
  readOnly,
  resolveLanguageName,
  rules = [],
  sourceLinks = [],
  stepLinks,
}) => {
  const title = `Attempt ${index + 1}`;
  const attemptIssues = issues.filter((issue) => issue.itemId === attempt.id);
  const issueFor = (control: WorkflowValidationIssue["control"]) =>
    attemptIssues.find((issue) => issue.control === control)?.message;
  const otherIssues = attemptIssues.filter(
    (issue) =>
      issue.control === undefined ||
      !["languages", "triggers", "missingDays"].includes(issue.control),
  );
  const badges = attemptConditionBadges(attempt, resolveLanguageName);
  const warning = readOnly ? null : sourceWarning(attempt, capabilities);
  const hasTranslation = translateStepOf(attempt) !== undefined;
  const description =
    readOnly && attempt.source === "providers"
      ? defaultProvidersDescription
      : sourceDescriptions[attempt.source];

  return (
    <Card
      withBorder
      padding="md"
      id={readOnly ? undefined : workflowElementIds.attempt(attempt.id)}
      tabIndex={readOnly ? undefined : -1}
      data-attempt-id={attempt.id}
      className={`${styles.requirement} ${styles.attempt}`}
      role="group"
      aria-label={title}
    >
      <Stack gap="sm">
        <Group
          justify="space-between"
          align="center"
          wrap="wrap"
          gap="xs"
          className={styles.requirementHeader}
        >
          <Group gap="xs" align="center" wrap="wrap">
            <span className={styles.numberBadge} aria-hidden>
              {index + 1}
            </span>
            <Text fw={600}>{title}</Text>
            {badges.map((badge) => (
              <Badge key={badge} variant="light" color="secondary">
                {badge}
              </Badge>
            ))}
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
                label={`Remove ${title}`}
                icon={faTrash}
                c="danger"
                className={styles.touchAction}
                onClick={onRemove}
              ></Action>
            </Group>
          )}
        </Group>

        {readOnly ? (
          <Text size="sm">
            Get it from: <strong>{sourceLabels[attempt.source]}</strong>
          </Text>
        ) : (
          <Select
            id={workflowElementIds.control(attempt.id, "source")}
            label="Get it from"
            aria-label={`${title} source`}
            allowDeselect={false}
            data={sourceOptions}
            value={attempt.source}
            onChange={(value) => {
              if (value) {
                onSourceChange(value as Workflow.SourceType);
              }
            }}
          ></Select>
        )}
        <Text size="xs" c="dimmed">
          {description}
          {attempt.source === "existing" &&
            " It needs a translation step, which says the language to translate from."}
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

        {readOnly ? (
          <Text size="sm" c="dimmed">
            {describeAttemptConditions(attempt, resolveLanguageName)}
          </Text>
        ) : (
          <div className={styles.conditions}>
            <Stack gap={4}>
              <Text size="sm" fw={500}>
                Use it for
              </Text>
              <SegmentedControl
                size="sm"
                aria-label={`${title} languages`}
                data={[
                  { value: "all", label: "All languages" },
                  { value: "some", label: "Only these" },
                ]}
                value={attempt.languages === null ? "all" : "some"}
                onChange={(value) =>
                  onChange({ languages: value === "all" ? null : [] })
                }
              ></SegmentedControl>
              {attempt.languages !== null && (
                <MultiSelect
                  id={workflowElementIds.control(attempt.id, "languages")}
                  aria-label={`${title} languages to use it for`}
                  placeholder="Choose languages"
                  searchable
                  data={languageData}
                  value={attempt.languages}
                  error={issueFor("languages")}
                  onChange={(languages) => onChange({ languages })}
                ></MultiSelect>
              )}
              <Text size="xs" c="dimmed">
                {hasTranslation
                  ? "The wanted languages, not the language translated from."
                  : "The wanted languages of your languages profiles."}
              </Text>
            </Stack>
            <div
              id={workflowElementIds.control(attempt.id, "triggers")}
              tabIndex={-1}
            >
              <Checkbox.Group
                label="When"
                aria-label={`${title} searches`}
                value={attempt.triggers}
                error={issueFor("triggers")}
                onChange={(values) =>
                  onChange({
                    triggers: allTriggers.filter((trigger) =>
                      values.includes(trigger),
                    ),
                  })
                }
              >
                <Stack gap={6} mt={4}>
                  {allTriggers.map((trigger) => (
                    <Checkbox
                      key={trigger}
                      value={trigger}
                      label={triggerLabels[trigger]}
                    ></Checkbox>
                  ))}
                </Stack>
              </Checkbox.Group>
              <Text size="xs" c="dimmed" mt={4}>
                Imports are the searches started when a new file arrives, or
                when you play an item in Plex. Upgrades ignore these boxes and
                the delay.
              </Text>
            </div>
            <NumberInput
              id={workflowElementIds.control(attempt.id, "missingDays")}
              label="Only after missing for"
              aria-label={`${title} days missing`}
              description='Days since the subtitle went missing. 0 runs it at once. Manual searches never wait, but "Run Scheduled Search Now" on Wanted counts as a scheduled search.'
              suffix=" days"
              min={0}
              allowDecimal={false}
              allowNegative={false}
              value={attempt.missingDays}
              error={issueFor("missingDays")}
              onChange={(value) =>
                onChange({ missingDays: typeof value === "number" ? value : 0 })
              }
            ></NumberInput>
          </div>
        )}

        {rules.length > 0 && (
          <List size="sm" spacing={2}>
            {rules.map((rule) => (
              <List.Item key={rule}>{rule}</List.Item>
            ))}
          </List>
        )}

        {sourceLinks.length > 0 && (
          <Text size="xs">
            Controlled by{" "}
            {sourceLinks.map((link, position) => (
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

        {(attempt.transforms.length > 0 || !readOnly) && (
          <Text size="sm" fw={500}>
            Then
          </Text>
        )}
        <StepList
          steps={attempt.transforms}
          attemptTitle={title}
          attemptSource={attempt.source}
          readOnly={readOnly}
          addableTypes={attemptStepTypes.filter(
            (type) => type !== "translate" || !hasTranslation,
          )}
          addButtonId={workflowElementIds.addStep(attempt.id)}
          addLabel="Add step"
          languageData={languageData}
          resolveLanguageName={resolveLanguageName}
          defaultSource={defaultSource}
          capabilities={capabilities}
          issues={issues}
          linksFor={stepLinks}
          onAdd={onAddStep}
          onChange={onChangeStep}
          onMove={onMoveStep}
          onRemove={onRemoveStep}
        ></StepList>

        {otherIssues.map((issue) => (
          <Text key={issue.message} size="xs" c="var(--mantine-color-error)">
            {issue.message}
          </Text>
        ))}
      </Stack>
    </Card>
  );
};

export default AttemptCard;
