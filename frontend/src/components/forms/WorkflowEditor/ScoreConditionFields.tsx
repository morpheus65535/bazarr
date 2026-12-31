import { FunctionComponent } from "react";
import { NumberInput, Select, Stack, Text } from "@mantine/core";
import {
  describeScoreCondition,
  hasScoreCondition,
} from "@/utilities/workflowSummary";
import { workflowElementIds } from "./workflowValidation";
import styles from "./WorkflowEditor.module.scss";

export interface ScoreConditionFieldsProps {
  stepId: string;
  // Name of the step for the labels, e.g. "Final step 1".
  title: string;
  condition: Workflow.ScoreCondition;
  readOnly: boolean;
  episodeError?: string;
  movieError?: string;
  onChange: (condition: Workflow.ScoreCondition) => void;
}

const operatorOptions = [
  { value: "lte", label: "at most" },
  { value: "lt", label: "below" },
];

const scoreNote =
  "A translation gets the default score of the translator, a Whisper subtitle its computed score and an extracted track 100%.";

// An emptied field is no threshold.
const toThreshold = (value: number | string): number | null =>
  typeof value === "number" ? value : null;

const ScoreConditionFields: FunctionComponent<ScoreConditionFieldsProps> = ({
  condition,
  episodeError,
  movieError,
  onChange,
  readOnly,
  stepId,
  title,
}) => {
  const description = describeScoreCondition(condition);

  if (readOnly) {
    return (
      <Text size="sm" c="dimmed">
        {description}
      </Text>
    );
  }

  return (
    <Stack gap={4}>
      <Text size="sm" fw={500}>
        Run only if the score is
      </Text>
      <div className={styles.scoreFields}>
        <Select
          id={workflowElementIds.control(stepId, "operator")}
          aria-label={`${title} score comparison`}
          allowDeselect={false}
          data={operatorOptions}
          value={condition.operator}
          onChange={(value) => {
            if (value === "lte" || value === "lt") {
              onChange({ ...condition, operator: value });
            }
          }}
        ></Select>
        <NumberInput
          id={workflowElementIds.control(stepId, "episode")}
          label="Episodes and sports"
          aria-label={`${title} episodes and sports score`}
          placeholder="Any score"
          suffix="%"
          min={0}
          max={100}
          allowDecimal={false}
          allowNegative={false}
          value={condition.episode ?? ""}
          error={episodeError}
          onChange={(value) =>
            onChange({ ...condition, episode: toThreshold(value) })
          }
        ></NumberInput>
        <NumberInput
          id={workflowElementIds.control(stepId, "movie")}
          label="Movies"
          aria-label={`${title} movies score`}
          placeholder="Any score"
          suffix="%"
          min={0}
          max={100}
          allowDecimal={false}
          allowNegative={false}
          value={condition.movie ?? ""}
          error={movieError}
          onChange={(value) =>
            onChange({ ...condition, movie: toThreshold(value) })
          }
        ></NumberInput>
      </div>
      <Text size="xs" c="dimmed">
        {description}
        {hasScoreCondition(condition)
          ? ` ${scoreNote}`
          : " Leave empty for no limit."}
      </Text>
    </Stack>
  );
};

export default ScoreConditionFields;
