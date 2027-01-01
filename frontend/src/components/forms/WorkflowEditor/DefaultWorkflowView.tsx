import { Fragment, FunctionComponent, useMemo, useState } from "react";
import { Link } from "react-router";
import {
  Anchor,
  Badge,
  Button,
  Grid,
  Group,
  List,
  Stack,
  Tabs,
  Text,
  Title,
} from "@mantine/core";
import { faCopy } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useSystemSettings } from "@/apis/hooks";
import { createLanguageNameResolver } from "@/utilities/languages";
import {
  defaultAttemptRules,
  disabledDefaultSteps,
  sourceSettingLinks,
  stepSettingLinks,
  summarizeWorkflow,
} from "@/utilities/workflowSummary";
import AttemptCard from "./AttemptCard";
import StepList from "./StepList";
import { ReadOnlyWorkflowEditorProps } from "./types";
import { useEscapeKey } from "./useEscapeKey";
import WorkflowSummary from "./WorkflowSummary";
import styles from "./WorkflowEditor.module.scss";

const mediaTabs: { value: Workflow.MediaType; label: string }[] = [
  { value: "series", label: "Series" },
  { value: "movie", label: "Movies" },
  { value: "sports", label: "Sports" },
];

const ignore = () => undefined;

interface DefaultWorkflowPanelProps {
  workflow: Workflow.Item;
  mediaType: Workflow.MediaType;
  languages: readonly Language.Info[];
  defaultSource: string | null | undefined;
}

const DefaultWorkflowPanel: FunctionComponent<DefaultWorkflowPanelProps> = ({
  defaultSource,
  languages,
  mediaType,
  workflow,
}) => {
  const resolveLanguageName = useMemo(
    () => createLanguageNameResolver(languages),
    [languages],
  );
  const options = useMemo(
    () => ({ resolveLanguageName, defaultSource }),
    [defaultSource, resolveLanguageName],
  );
  const summary = useMemo(
    () => summarizeWorkflow(workflow, options),
    [options, workflow],
  );
  const disabled = useMemo(() => disabledDefaultSteps(workflow), [workflow]);

  return (
    <Grid>
      <Grid.Col span={{ base: 12, md: 8 }}>
        <Stack gap="lg">
          <section className={styles.section}>
            <div>
              <Title order={4}>How Bazarr gets a subtitle</Title>
              <Text size="sm" c="dimmed">
                Attempts run in order until one succeeds.
              </Text>
            </div>
            <div className={styles.requirements}>
              {workflow.attempts.map((attempt, index) => (
                <Fragment key={attempt.id}>
                  {index > 0 && (
                    <div className={styles.connector} aria-hidden>
                      If it fails, try the next
                    </div>
                  )}
                  <AttemptCard
                    attempt={attempt}
                    index={index}
                    count={workflow.attempts.length}
                    readOnly
                    languageData={[]}
                    resolveLanguageName={resolveLanguageName}
                    defaultSource={defaultSource}
                    issues={[]}
                    rules={defaultAttemptRules(
                      attempt,
                      index,
                      workflow,
                      options,
                    )}
                    sourceLinks={sourceSettingLinks(attempt, mediaType)}
                    stepLinks={stepSettingLinks}
                    onSourceChange={ignore}
                    onChange={ignore}
                    onMove={ignore}
                    onRemove={ignore}
                    onAddStep={ignore}
                    onChangeStep={ignore}
                    onMoveStep={ignore}
                    onRemoveStep={ignore}
                  ></AttemptCard>
                </Fragment>
              ))}
            </div>
            <Text size="sm" c="dimmed">
              If every attempt fails, Bazarr tries again later. Upgrades use the
              searches only, never the translations.
            </Text>
          </section>

          <section className={styles.section}>
            <div>
              <Title order={4}>Once a subtitle is found</Title>
              <Text size="sm" c="dimmed">
                These steps also run on a subtitle you pick or upload yourself.
                An upload runs the command first, whatever the score, and is
                synchronized only if no threshold is set or it allows 100%.
              </Text>
            </div>
            {workflow.finalSteps.length === 0 && (
              <Text size="sm">No step is turned on in the settings.</Text>
            )}
            <StepList
              steps={workflow.finalSteps}
              readOnly
              addableTypes={[]}
              addButtonId=""
              addLabel=""
              languageData={[]}
              resolveLanguageName={resolveLanguageName}
              defaultSource={defaultSource}
              issues={[]}
              linksFor={stepSettingLinks}
              onAdd={ignore}
              onChange={ignore}
              onMove={ignore}
              onRemove={ignore}
            ></StepList>
            {disabled.length > 0 && (
              <List size="sm" spacing={2}>
                {disabled.map((item) => (
                  <List.Item key={item.text}>
                    {item.text}{" "}
                    <Anchor component={Link} to={item.link.to} size="sm">
                      {item.link.label} settings
                    </Anchor>
                  </List.Item>
                ))}
              </List>
            )}
          </section>
        </Stack>
      </Grid.Col>

      <Grid.Col span={{ base: 12, md: 4 }}>
        <div className={styles.summaryPanel}>
          <WorkflowSummary summary={summary}></WorkflowSummary>
        </div>
      </Grid.Col>
    </Grid>
  );
};

const DefaultWorkflowView: FunctionComponent<ReadOnlyWorkflowEditorProps> = ({
  capabilities,
  defaults,
  isDuplicating,
  languages,
  onCancel,
  onDuplicate,
}) => {
  const [mediaType, setMediaType] = useState<Workflow.MediaType>("series");
  const { data: settings } = useSystemSettings();
  const tabs = mediaTabs.filter(
    (tab) => tab.value !== "sports" || settings?.general.use_sportarr,
  );
  const defaultSource = capabilities?.transforms.translate.defaultSource;

  useEscapeKey(onCancel);

  return (
    <Stack gap="lg" className={styles.editor}>
      <Group
        justify="space-between"
        align="center"
        wrap="wrap"
        gap="sm"
        className={styles.header}
      >
        <Group gap="xs" align="center">
          <Title order={3}>Default workflow</Title>
          <Badge variant="light" color="secondary">
            Read-only
          </Badge>
        </Group>
        <Group gap="xs" align="center">
          <Button variant="default" type="button" onClick={onCancel}>
            Close
          </Button>
          <Button
            type="button"
            leftSection={<FontAwesomeIcon icon={faCopy} />}
            loading={isDuplicating}
            onClick={() => onDuplicate(mediaType)}
          >
            Duplicate
          </Button>
        </Group>
      </Group>

      <Text size="sm" c="dimmed">
        Bazarr builds this workflow from your settings, so it cannot be edited
        here: follow the links to change a setting. Duplicate it to start a
        custom workflow from the visible tab. The copy searches embedded
        subtitles and Whisper in attempts of their own.
      </Text>

      <Tabs
        value={mediaType}
        onChange={(value) => {
          if (value === "series" || value === "movie" || value === "sports") {
            setMediaType(value);
          }
        }}
      >
        <Tabs.List>
          {tabs.map((tab) => (
            <Tabs.Tab key={tab.value} value={tab.value}>
              {tab.label}
            </Tabs.Tab>
          ))}
        </Tabs.List>
        {tabs.map((tab) => (
          <Tabs.Panel key={tab.value} value={tab.value} pt="md">
            <DefaultWorkflowPanel
              workflow={defaults[tab.value]}
              mediaType={tab.value}
              languages={languages}
              defaultSource={defaultSource}
            ></DefaultWorkflowPanel>
          </Tabs.Panel>
        ))}
      </Tabs>
    </Stack>
  );
};

export default DefaultWorkflowView;
