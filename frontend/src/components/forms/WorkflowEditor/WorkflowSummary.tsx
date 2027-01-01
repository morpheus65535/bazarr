import { FunctionComponent } from "react";
import { Card, Divider, Stack, Text, Title } from "@mantine/core";
import {
  faCircleCheck,
  faListOl,
  faRotate,
  faTriangleExclamation,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { WorkflowSummary as Summary } from "@/utilities/workflowSummary";
import styles from "./WorkflowEditor.module.scss";

export interface WorkflowSummaryProps {
  summary: Summary;
}

const Warnings: FunctionComponent<{ warnings: readonly string[] }> = ({
  warnings,
}) => (
  <>
    {warnings.map((warning) => (
      <Text
        key={warning}
        size="xs"
        c="var(--mantine-color-warning-text)"
        className={styles.summaryHeading}
      >
        <FontAwesomeIcon icon={faTriangleExclamation} />
        {warning}
      </Text>
    ))}
  </>
);

const WorkflowSummary: FunctionComponent<WorkflowSummaryProps> = ({
  summary,
}) => {
  return (
    <Card withBorder padding="md" aria-label="What this means">
      <Stack gap="sm">
        <Title order={4}>What this means</Title>

        <Stack gap="xs">
          {summary.attempts.map((attempt, index) => (
            <div
              key={`${attempt.label}-${index}`}
              className={styles.summaryRequirement}
            >
              <Text
                size="xs"
                c="dimmed"
                tt="uppercase"
                className={styles.summaryHeading}
              >
                <FontAwesomeIcon icon={faListOl} />
                {attempt.label}
              </Text>
              <Text size="sm">{attempt.text}</Text>
              <Warnings warnings={attempt.warnings}></Warnings>
            </div>
          ))}
          <Text size="xs" c="dimmed" className={styles.summaryHeading}>
            <FontAwesomeIcon icon={faRotate} />
            {summary.fallthrough}
          </Text>
          <Warnings warnings={summary.coverageWarnings}></Warnings>
        </Stack>

        <Divider></Divider>

        <div>
          <Text
            size="xs"
            c="dimmed"
            tt="uppercase"
            className={styles.summaryHeading}
          >
            <FontAwesomeIcon icon={faCircleCheck} />
            Once a subtitle is found
          </Text>
          <Text size="sm">{summary.finalSteps}</Text>
          <Warnings warnings={summary.finalWarnings}></Warnings>
        </div>

        <Divider></Divider>

        <Text size="sm" c="dimmed">
          {summary.always}
        </Text>
      </Stack>
    </Card>
  );
};

export default WorkflowSummary;
