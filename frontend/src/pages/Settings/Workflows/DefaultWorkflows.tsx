import { FunctionComponent } from "react";
import { useSystemSettings } from "@/apis/hooks";
import { useWorkflowOptions } from "@/components/forms/workflowOptions";
import { DefaultWorkflowId } from "@/constants";
import {
  Message,
  Section,
  Selector,
  SelectorProps,
} from "@/pages/Settings/components";

// The value is always a workflow id, so the selector cannot be emptied.
const workflowSettingOptions = { defaultValue: DefaultWorkflowId };

const WorkflowSelector: FunctionComponent<
  Pick<SelectorProps<number>, "label" | "settingKey">
> = ({ ...props }) => {
  const { options } = useWorkflowOptions();

  return (
    <Selector
      {...props}
      allowDeselect={false}
      options={options}
      settingOptions={workflowSettingOptions}
    ></Selector>
  );
};

// The workflow given to media when it is added to Bazarr.
const DefaultWorkflows: FunctionComponent = () => {
  const { data: settings } = useSystemSettings();

  return (
    <Section
      header="Default Workflows For Newly Added Media"
      summary="Apply a subtitle workflow automatically to new content"
    >
      <Message>
        New content gets the workflow selected below. A matching workflow tag
        takes precedence.
      </Message>
      <WorkflowSelector
        label="Series workflow"
        settingKey="settings-general-serie_default_workflow"
      ></WorkflowSelector>
      <WorkflowSelector
        label="Movies workflow"
        settingKey="settings-general-movie_default_workflow"
      ></WorkflowSelector>
      {settings?.general.use_sportarr && (
        <WorkflowSelector
          label="Leagues workflow"
          settingKey="settings-general-league_default_workflow"
        ></WorkflowSelector>
      )}
    </Section>
  );
};

export default DefaultWorkflows;
