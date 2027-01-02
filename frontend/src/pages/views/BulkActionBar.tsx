import { useCallback, useMemo } from "react";
import { Box, Button, Group, Text, useCombobox } from "@mantine/core";
import { faCheck } from "@fortawesome/free-solid-svg-icons";
import { UseMutationResult } from "@tanstack/react-query";
import { chunk, groupBy } from "lodash";
import { useIsAnyMutationRunning, useLanguageProfiles } from "@/apis/hooks";
import { GroupedSelector, GroupedSelectorOptions, Toolbox } from "@/components";
import LanguageProfileName from "@/components/bazarr/LanguageProfile";
import { useWorkflowOptions } from "@/components/forms/workflowOptions";
import { useSelectorOptions } from "@/utilities";
import { BulkSelection, StagedChange } from "@/utilities/bulkSelection";

// Module-scoped so useSelectorOptions stays referentially stable across
// renders (this component re-renders on every selection change).
const profileName = (v: Language.Profile) => v.name;

export const PendingChange = ({ change }: { change: StagedChange }) => {
  const { options } = useWorkflowOptions();

  return (
    <>
      {change.profileId !== undefined && (
        <div>
          Pending:{" "}
          <LanguageProfileName
            index={change.profileId}
            empty="No profile"
          ></LanguageProfileName>
        </div>
      )}
      {change.workflowId !== undefined && (
        <div>
          Pending workflow:{" "}
          {options.find((v) => v.value === change.workflowId)?.label ??
            "Unknown workflow"}
        </div>
      )}
    </>
  );
};

interface ControlsProps {
  selection: BulkSelection;
  totalCount: number;
  loadedIds: number[];
  // "this page" (table) or "loaded" (poster, infinite scroll)
  loadedLabel: string;
  onSelectAllMatching: () => void;
  isSelectingAllMatching: boolean;
}

export const BulkActionBarControls = (props: ControlsProps) => {
  const {
    selection,
    totalCount,
    loadedIds,
    loadedLabel,
    onSelectAllMatching,
    isSelectingAllMatching,
  } = props;

  const { selectedIds, dirties } = selection;

  const { data: profiles } = useLanguageProfiles();
  const profileOptions = useSelectorOptions(profiles ?? [], profileName);

  const profileOptionsWithAction = useMemo<GroupedSelectorOptions<string>[]>(
    () => [
      {
        group: "Actions",
        items: [{ label: "Clear", value: "", profileId: null }],
      },
      {
        group: "Profiles",
        items: profileOptions.options.map((a) => ({
          value: a.value.profileId.toString(),
          label: a.label,
          profileId: a.value.profileId,
        })),
      },
    ],
    [profileOptions.options],
  );

  const { options: workflowOptions } = useWorkflowOptions();

  const workflowGroups = useMemo<GroupedSelectorOptions<string>[]>(
    () => [
      {
        group: "Workflows",
        items: workflowOptions.map((v) => ({
          value: v.value.toString(),
          label: v.label,
        })),
      },
    ],
    [workflowOptions],
  );

  const combobox = useCombobox();
  const workflowCombobox = useCombobox();

  const hasStagedProfile = Array.from(dirties.values()).some(
    (v) => v.profileId !== undefined,
  );

  return (
    <Group gap="sm" wrap="wrap" align="center" data-onboarding="media-bulk">
      {hasStagedProfile && <span data-onboarding="profile-staged" hidden />}
      {selectedIds.size > 0 && <span data-onboarding="media-selected" hidden />}
      <Text size="sm">
        {selectedIds.size} selected
        {dirties.size > 0 && ` · ${dirties.size} pending`}
      </Text>
      {loadedIds.length > 0 && (
        <Button
          variant="outline"
          color="gray"
          size="xs"
          onClick={() => selection.setMany(loadedIds, true)}
        >
          {`Select all ${loadedIds.length} ${loadedLabel}`}
        </Button>
      )}
      {selectedIds.size < totalCount &&
        (isSelectingAllMatching ? (
          <Text size="sm" c="dimmed">
            Selecting all matching filters…
          </Text>
        ) : (
          <Button
            variant="outline"
            color="gray"
            size="xs"
            onClick={onSelectAllMatching}
          >
            {`Select all ${totalCount} matching filters`}
          </Button>
        ))}

      <Box data-onboarding="media-profile">
        <GroupedSelector
          onClick={() => combobox.openDropdown()}
          onDropdownClose={() => combobox.resetSelectedOption()}
          placeholder="Change Profile"
          withCheckIcon={false}
          options={profileOptionsWithAction}
          disabled={selectedIds.size === 0}
          comboboxProps={{
            store: combobox,
            onOptionSubmit: (value) => {
              selection.stage({ profileId: value ? +value : null });
            },
          }}
        ></GroupedSelector>
      </Box>

      <Box>
        <GroupedSelector
          onClick={() => workflowCombobox.openDropdown()}
          onDropdownClose={() => workflowCombobox.resetSelectedOption()}
          placeholder="Change Workflow"
          withCheckIcon={false}
          options={workflowGroups}
          disabled={selectedIds.size === 0}
          comboboxProps={{
            store: workflowCombobox,
            onOptionSubmit: (value) => {
              selection.stage({ workflowId: +value });
            },
          }}
        ></GroupedSelector>
      </Box>
    </Group>
  );
};

interface SaveButtonProps {
  selection: BulkSelection;
  mutation: UseMutationResult<void, unknown, FormType.ModifyItem>;
}

export const BulkActionBarSaveButton = (props: SaveButtonProps) => {
  const { selection, mutation } = props;
  const { dirties } = selection;

  const hasTask = useIsAnyMutationRunning();
  const { mutateAsync } = mutation;

  // A request has one set of fields for all its ids, so items are grouped by
  // what was staged for them. Chunked to avoid oversized payloads for large
  // selections; sequential to avoid unthrottled server load.
  const save = useCallback(async () => {
    const chunkSize = 1000;

    const groups = groupBy(
      Array.from(dirties.entries()),
      ([, change]) =>
        `${change.profileId !== undefined},${change.workflowId !== undefined}`,
    );

    for (const group of Object.values(groups)) {
      for (const batch of chunk(group, chunkSize)) {
        const form: FormType.ModifyItem = { id: batch.map(([id]) => id) };
        const [, first] = batch[0];

        if (first.profileId !== undefined) {
          form.profileId = batch.map(([, change]) => change.profileId ?? null);
        }
        if (first.workflowId !== undefined) {
          form.workflowId = batch.map(([, change]) => change.workflowId!);
        }

        await mutateAsync(form);
      }
    }
  }, [dirties, mutateAsync]);

  return (
    <Toolbox.MutateButton
      icon={faCheck}
      data-onboarding="media-save"
      disabled={dirties.size === 0 || hasTask}
      promise={save}
      onSuccess={selection.deactivate}
    >
      {`Save (${dirties.size})`}
    </Toolbox.MutateButton>
  );
};
