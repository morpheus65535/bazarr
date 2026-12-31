import { FunctionComponent, useMemo } from "react";
import { Input } from "@mantine/core";
import {
  MultiSelector,
  MultiSelectorProps,
  SelectorOption,
} from "@/components";
import { useWorkflowOptions } from "@/components/forms/workflowOptions";
import { DefaultWorkflowId } from "@/constants";
import { Selector, SelectorProps } from "@/pages/Settings/components";
import {
  HookType,
  useFormActions,
} from "@/pages/Settings/utilities/FormValues";
import { BaseInput } from "@/pages/Settings/utilities/hooks";
import { useSelectorOptions } from "@/utilities";
import {
  useLatestEnabledLanguages,
  useLatestProfiles,
} from "./useLatestLanguages";

type LanguageSelectorProps = Omit<
  MultiSelectorProps<Language.Info>,
  "options" | "value" | "onChange"
> & {
  options: readonly Language.Info[];
};

export const LanguageSelector: FunctionComponent<
  LanguageSelectorProps & BaseInput<string[]>
> = ({ settingKey, label, options }) => {
  const enabled = useLatestEnabledLanguages();
  const { setValue } = useFormActions();

  const wrappedOptions = useSelectorOptions(options, (value) => value.name);

  return (
    <Input.Wrapper label={label}>
      <MultiSelector
        {...wrappedOptions}
        value={enabled}
        searchable
        onChange={(val) => {
          setValue(val, settingKey, ((value: Language.Info[]) =>
            value.map((v) => v.code2)) as HookType);
        }}
      ></MultiSelector>
    </Input.Wrapper>
  );
};

export const ProfileSelector: FunctionComponent<
  Omit<SelectorProps<number>, "settingOptions" | "options" | "clearable">
> = ({ ...props }) => {
  const profiles = useLatestProfiles();

  const profileOptions = useMemo<SelectorOption<number>[]>(
    () =>
      profiles.map((v) => {
        return { label: v.name, value: v.profileId };
      }),
    [profiles],
  );

  return (
    <Selector
      {...props}
      clearable
      options={profileOptions}
      settingOptions={{ onSubmit: (v) => (v === null ? "" : v) }}
    ></Selector>
  );
};

// The value is always a workflow id, so the selector cannot be emptied.
const workflowSettingOptions = { defaultValue: DefaultWorkflowId };

export const WorkflowSelector: FunctionComponent<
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
