import { FunctionComponent } from "react";
import { Accordion, Badge, Group, Stack, Text, TextInput } from "@mantine/core";
import { workflowElementIds } from "./workflowValidation";

export interface AdvancedSettingsProps {
  tag: string | null;
  tagError?: string;
  opened: boolean;
  onOpenedChange: (opened: boolean) => void;
  onTagChange: (tag: string | null) => void;
}

const normalizeTag = (value: string): string =>
  value.toLowerCase().trim().replace(/\s+/g, "_");

const panelValue = "advanced";

const AdvancedSettings: FunctionComponent<AdvancedSettingsProps> = ({
  onOpenedChange,
  onTagChange,
  opened,
  tag,
  tagError,
}) => {
  return (
    <Accordion
      variant="separated"
      chevronPosition="right"
      value={opened ? panelValue : null}
      onChange={(value) => onOpenedChange(value === panelValue)}
    >
      <Accordion.Item value={panelValue}>
        <Accordion.Control>
          <Stack gap={2}>
            <Group gap="xs" wrap="nowrap">
              <Text fw={600}>Advanced settings</Text>
              <Badge size="xs" variant="light" color="secondary">
                {tag ? 1 : 0} configured
              </Badge>
            </Group>
            {tag && (
              <Text size="xs" c="dimmed">
                tag
              </Text>
            )}
          </Stack>
        </Accordion.Control>
        <Accordion.Panel>
          <Stack gap="sm">
            <TextInput
              id={workflowElementIds.tag}
              label="Tag"
              placeholder="Optional tag"
              value={tag ?? ""}
              error={tagError}
              onChange={(event) =>
                onTagChange(event.currentTarget.value || null)
              }
              onBlur={(event) =>
                onTagChange(normalizeTag(event.currentTarget.value) || null)
              }
            ></TextInput>
            <Text size="sm" c="dimmed">
              Assigns this workflow automatically to the series, movies and
              sports leagues with this Sonarr, Radarr or Sportarr tag, when tag
              assignment is enabled for them in the languages settings. Each tag
              can belong to one workflow only.
            </Text>
          </Stack>
        </Accordion.Panel>
      </Accordion.Item>
    </Accordion>
  );
};

export default AdvancedSettings;
