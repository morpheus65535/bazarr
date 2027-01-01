import { FunctionComponent, useMemo } from "react";
import { Badge, Button, Card, Group, Stack, Text } from "@mantine/core";
import { faPlus, faRoute } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { createLanguageNameResolver } from "@/utilities/languages";
import { describeUsage, summarizeWorkflow } from "@/utilities/workflowSummary";
import { createActionId, editActionId, viewDefaultActionId } from "./actionIds";
import styles from "./WorkflowsList.module.scss";

export interface WorkflowsListProps {
  // Custom workflows.
  workflows: readonly Workflow.Item[];
  languages: readonly Language.Info[];
  // Absent until loaded: no warning.
  capabilities?: Workflow.Capabilities;
  duplicatingId: number | null;
  deletingId: number | null;
  onCreate: () => void;
  onViewDefault: () => void;
  onEdit: (workflow: Workflow.Item) => void;
  onDuplicate: (workflow: Workflow.Item) => void;
  onDelete: (workflow: Workflow.Item) => void;
}

const WorkflowsList: FunctionComponent<WorkflowsListProps> = ({
  capabilities,
  deletingId,
  duplicatingId,
  languages,
  onCreate,
  onDelete,
  onDuplicate,
  onEdit,
  onViewDefault,
  workflows,
}) => {
  const summaries = useMemo(() => {
    const options = {
      resolveLanguageName: createLanguageNameResolver(languages),
      defaultSource: capabilities?.transforms.translate.defaultSource,
      capabilities,
    };

    return workflows.map((workflow) => summarizeWorkflow(workflow, options));
  }, [capabilities, languages, workflows]);

  return (
    <Stack gap="md">
      <Group justify="space-between" align="center" wrap="wrap">
        <Text size="sm" c="dimmed">
          {workflows.length} custom workflow
          {workflows.length === 1 ? "" : "s"}
        </Text>
        <Button
          id={createActionId}
          onClick={onCreate}
          leftSection={<FontAwesomeIcon icon={faPlus} />}
        >
          Create workflow
        </Button>
      </Group>

      <Stack gap="sm">
        <Card
          withBorder
          padding="md"
          className={styles.entry}
          role="group"
          aria-label="Default workflow"
        >
          <Group justify="space-between" align="flex-start" gap="xs">
            <Stack gap={4}>
              <Group gap="xs">
                <Text fw={600}>Default workflow</Text>
                <Badge size="xs" variant="light" color="secondary">
                  Read-only
                </Badge>
              </Group>
              <Text size="sm" c="dimmed">
                Built from your settings. View it to see its steps or to
                duplicate it.
              </Text>
            </Stack>
            <Button
              id={viewDefaultActionId}
              size="xs"
              variant="default"
              aria-label="View default workflow"
              onClick={onViewDefault}
            >
              View
            </Button>
          </Group>
        </Card>

        {workflows.map((workflow, index) => {
          const summary = summaries[index];
          const warnings = [
            ...new Set([
              ...summary.attempts.flatMap((attempt) => attempt.warnings),
              ...summary.coverageWarnings,
              ...summary.finalWarnings,
            ]),
          ];
          const attemptCount = workflow.attempts.length;
          const usage = workflow.usage && describeUsage(workflow.usage);

          return (
            <Card
              key={workflow.workflowId}
              withBorder
              padding="md"
              className={styles.entry}
              role="group"
              aria-label={workflow.name}
            >
              <Stack gap="xs">
                <Group
                  justify="space-between"
                  align="flex-start"
                  wrap="wrap"
                  gap="xs"
                >
                  <Group gap="xs" align="center" wrap="wrap">
                    <Text fw={600}>{workflow.name}</Text>
                    {workflow.tag && (
                      <Badge size="xs" variant="light" color="secondary">
                        {workflow.tag}
                      </Badge>
                    )}
                    <Badge size="xs" variant="default">
                      {attemptCount} attempt{attemptCount === 1 ? "" : "s"}
                    </Badge>
                  </Group>
                  <Group gap="xs">
                    <Button
                      id={editActionId(workflow.workflowId)}
                      size="xs"
                      variant="default"
                      aria-label={`Edit ${workflow.name}`}
                      onClick={() => onEdit(workflow)}
                    >
                      Edit
                    </Button>
                    <Button
                      size="xs"
                      variant="subtle"
                      aria-label={`Duplicate ${workflow.name}`}
                      loading={duplicatingId === workflow.workflowId}
                      onClick={() => onDuplicate(workflow)}
                    >
                      Duplicate
                    </Button>
                    <Button
                      size="xs"
                      variant="subtle"
                      color="danger"
                      aria-label={`Delete ${workflow.name}`}
                      loading={deletingId === workflow.workflowId}
                      onClick={() => onDelete(workflow)}
                    >
                      Delete
                    </Button>
                  </Group>
                </Group>

                <Stack gap={4}>
                  {summary.attempts.map((attempt) => (
                    <Text key={attempt.label} size="sm">
                      {attempt.text}
                    </Text>
                  ))}
                  <Text size="sm" c="dimmed">
                    {summary.finalSteps}
                  </Text>
                  {workflow.usage && (
                    <Text size="sm" c="dimmed">
                      {usage ? `Used by ${usage}.` : "Not used by any media."}
                    </Text>
                  )}
                  {warnings.map((warning) => (
                    <Text
                      key={warning}
                      size="sm"
                      c="var(--mantine-color-warning-text)"
                    >
                      {warning}
                    </Text>
                  ))}
                </Stack>
              </Stack>
            </Card>
          );
        })}

        {workflows.length === 0 && (
          <Card withBorder padding="lg" className={styles.emptyState}>
            <Stack align="center" gap="xs">
              <FontAwesomeIcon icon={faRoute} size="2x" />
              <Text fw={600}>No custom workflows yet</Text>
              <Text size="sm" c="dimmed" ta="center">
                Create a workflow, or duplicate the default one, to choose how
                Bazarr gets the subtitles of some of your media.
              </Text>
            </Stack>
          </Card>
        )}
      </Stack>
    </Stack>
  );
};

export default WorkflowsList;
