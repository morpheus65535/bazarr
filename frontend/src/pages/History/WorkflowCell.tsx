import { Text } from "@mantine/core";
import { DefaultWorkflowId } from "@/constants";

const sourceLabels: Record<Workflow.SourceType, string> = {
  providers: "Subtitle providers",
  embedded: "Embedded track",
  whisper: "Whisper",
  existing: "Existing subtitle",
};

const WorkflowCell = ({ entry }: { entry: History.Base }) => {
  const { workflowId, workflowName, workflowAttempt } = entry;

  // Entries made before workflows existed.
  if (workflowId === null || workflowId === undefined) {
    return null;
  }

  const fallbackName =
    workflowId === DefaultWorkflowId ? "Default workflow" : "Deleted workflow";

  return (
    <>
      <Text size="sm">{workflowName ?? fallbackName}</Text>
      {workflowAttempt && (
        <Text size="xs" c="dimmed">
          {sourceLabels[workflowAttempt.source]}
        </Text>
      )}
    </>
  );
};

export default WorkflowCell;
