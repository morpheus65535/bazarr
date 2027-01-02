import { FunctionComponent, useMemo } from "react";
import { Button, Divider, Group, LoadingOverlay, Stack } from "@mantine/core";
import { useForm } from "@mantine/form";
import { showNotification } from "@mantine/notifications";
import { UseMutationResult } from "@tanstack/react-query";
import { upperFirst } from "lodash";
import { useLanguageProfiles } from "@/apis/hooks";
import { useWorkflowOptions } from "@/components/forms/workflowOptions";
import { MultiSelector, Selector } from "@/components/inputs";
import { DefaultWorkflowId } from "@/constants";
import { useModals, withModal } from "@/modules/modals";
import { notification } from "@/modules/task";
import { GetItemId, useSelectorOptions } from "@/utilities";

interface Props {
  mutation: UseMutationResult<void, unknown, FormType.ModifyItem, unknown>;
  item: Item.Base | null;
  onComplete?: () => void;
  onCancel?: () => void;
}

const ItemEditForm: FunctionComponent<Props> = ({
  mutation,
  item,
  onComplete,
  onCancel,
}) => {
  const { data, isFetching } = useLanguageProfiles();
  const { isPending, mutate } = mutation;
  const modals = useModals();

  const profileOptions = useMemo(
    () =>
      (data ?? []).map((v) => ({
        value: v.profileId,
        label: v.name ?? "Unknown",
      })),
    [data],
  );

  const initialProfileId = item?.profileId ?? null;
  const initialWorkflowId = item?.workflowId ?? DefaultWorkflowId;

  const { options: workflowOptions, isUnavailable } =
    useWorkflowOptions(initialWorkflowId);

  // Ids, not list entries: the lists may load after the form is created.
  const form = useForm({
    initialValues: {
      profileId: initialProfileId,
      workflowId: initialWorkflowId,
    },
  });

  // Item code2 may be undefined or null if the audio language is Unknown
  const options = useSelectorOptions(
    item?.audioLanguage ?? [],
    (v) => v.name,
    (v) => v.code2 ?? "",
  );

  const isOverlayVisible = isPending || isFetching || item === null;

  return (
    <form
      onSubmit={form.onSubmit(({ profileId, workflowId }) => {
        const itemId = item ? GetItemId(item) : undefined;

        if (!itemId) {
          form.setErrors({ profileId: "Invalid profile" });
          return;
        }

        const profileChanged = profileId !== initialProfileId;
        const workflowChanged = workflowId !== initialWorkflowId;

        const close = () => {
          onComplete?.();
          modals.closeSelf();
        };

        if (!profileChanged && !workflowChanged) {
          close();
          return;
        }

        const [title, subject] = !workflowChanged
          ? ["Profile", "languages profile"]
          : !profileChanged
            ? ["Workflow", "subtitle workflow"]
            : ["Changes", "languages profile and subtitle workflow"];

        mutate(
          {
            id: [itemId],
            ...(profileChanged && { profileId: [profileId] }),
            ...(workflowChanged && { workflowId: [workflowId] }),
          },
          {
            onSuccess: () => {
              showNotification(
                notification.info(
                  `${title} Saved`,
                  `${upperFirst(subject)} updated successfully`,
                ),
              );
              close();
            },
            onError: () => {
              showNotification(
                notification.error(
                  "Save Failed",
                  `Could not update ${subject}`,
                ),
              );
            },
          },
        );
      })}
    >
      <LoadingOverlay visible={isOverlayVisible}></LoadingOverlay>
      <Stack>
        <MultiSelector
          label="Audio Languages"
          disabled
          {...options}
          value={item?.audioLanguage ?? []}
        ></MultiSelector>
        <Selector
          options={profileOptions}
          {...form.getInputProps("profileId")}
          clearable
          label="Languages Profile"
        ></Selector>
        <Selector
          options={workflowOptions}
          {...form.getInputProps("workflowId")}
          allowDeselect={false}
          label="Subtitle Workflow"
          description={
            isUnavailable
              ? "Could not load the list of custom workflows."
              : undefined
          }
        ></Selector>
        <Divider></Divider>
        <Group justify="right">
          <Button
            disabled={isOverlayVisible}
            onClick={() => {
              onCancel?.();
              modals.closeSelf();
            }}
            color="secondary"
            variant="subtle"
          >
            Cancel
          </Button>
          <Button disabled={isOverlayVisible} type="submit">
            Save
          </Button>
        </Group>
      </Stack>
    </form>
  );
};

export const ItemEditModal = withModal(ItemEditForm, "item-editor", {
  title: "Editor",
  size: "md",
});

export default ItemEditForm;
