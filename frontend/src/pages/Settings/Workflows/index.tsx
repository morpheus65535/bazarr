import {
  FunctionComponent,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { Alert, Button, Group, Loader, Stack, Text } from "@mantine/core";
import { modals } from "@mantine/modals";
import { showNotification } from "@mantine/notifications";
import { isAxiosError } from "axios";
import { isEqual } from "lodash";
import {
  getWorkflowValidationErrors,
  useCreateWorkflow,
  useDeleteWorkflow,
  useDuplicateWorkflow,
  usePreviewDefaultCopy,
  useUpdateWorkflow,
  useWorkflowCapabilities,
  useWorkflows,
} from "@/apis/hooks/workflows";
import WorkflowEditor from "@/components/forms/WorkflowEditor";
import {
  createWorkflowDefinition,
  draftToDefinition,
  toWorkflowDraft,
} from "@/components/forms/WorkflowEditor/workflowDraft";
import { notification } from "@/modules/task";
import { Layout, Section } from "@/pages/Settings/components";
import { useEnabledLanguages } from "@/utilities/languages";
import { describeUsage } from "@/utilities/workflowSummary";
import { createActionId, editActionId, viewDefaultActionId } from "./actionIds";
import DefaultWorkflows from "./DefaultWorkflows";
import WorkflowsList from "./WorkflowsList";

const noErrors: readonly Workflow.ValidationError[] = [];

// One editor is mounted per session, identified by its key.
type Session = { key: number } & (
  | { kind: "default" }
  | {
      kind: "create";
      workflow: Workflow.Definition;
      serverErrors: readonly Workflow.ValidationError[];
    }
  | {
      kind: "edit";
      workflow: Workflow.Item;
      serverErrors: readonly Workflow.ValidationError[];
      // It has been in the list: its absence now means it was deleted.
      isSeen: boolean;
      // A save found it deleted.
      isNotFound: boolean;
    }
);

// The definition of a saved workflow, to compare two versions of it.
const definitionOf = (workflow: Workflow.Item) =>
  draftToDefinition(toWorkflowDraft(workflow));

const notifyDuplicated = (workflow: Workflow.Item) =>
  showNotification(
    notification.success(
      "Workflow duplicated",
      `The copy is saved as "${workflow.name}".`,
    ),
  );

const SettingsWorkflowsView: FunctionComponent = () => {
  // The usage counts change whenever media are edited.
  const workflows = useWorkflows({ refetchOnMount: "always" });
  const languages = useEnabledLanguages();
  const { data: capabilities, isLoadingError: isCapabilitiesError } =
    useWorkflowCapabilities();
  const createWorkflow = useCreateWorkflow();
  const updateWorkflow = useUpdateWorkflow();
  const duplicateWorkflow = useDuplicateWorkflow();
  const previewCopy = usePreviewDefaultCopy();
  const deleteWorkflow = useDeleteWorkflow();

  const [session, setSession] = useState<Session | null>(null);
  const [isDraftDirty, setDraftDirty] = useState(false);
  const sessionCountRef = useRef(0);
  const returnFocusRef = useRef<string | null>(null);

  const nextKey = useCallback(() => {
    sessionCountRef.current += 1;
    return sessionCountRef.current;
  }, []);

  const closeEditor = useCallback(() => {
    setSession(null);
    setDraftDirty(false);
  }, []);

  // Apply a change to a session, unless it was closed in the meantime.
  const updateSession = useCallback(
    (key: number, change: (current: Session) => Session | null) =>
      setSession((current) =>
        current?.key === key ? change(current) : current,
      ),
    [],
  );

  const openCreate = useCallback(() => {
    returnFocusRef.current = createActionId;
    setSession({
      key: nextKey(),
      kind: "create",
      workflow: createWorkflowDefinition(),
      serverErrors: noErrors,
    });
  }, [nextKey]);

  const openDefault = useCallback(() => {
    returnFocusRef.current = viewDefaultActionId;
    setSession({ key: nextKey(), kind: "default" });
  }, [nextKey]);

  const openEdit = useCallback(
    (workflow: Workflow.Item) => {
      returnFocusRef.current = editActionId(workflow.workflowId);
      setSession({
        key: nextKey(),
        kind: "edit",
        workflow,
        serverErrors: noErrors,
        isSeen: true,
        isNotFound: false,
      });
    },
    [nextKey],
  );

  // Return focus to the control that opened the editor once the list is back.
  useEffect(() => {
    if (session !== null || returnFocusRef.current === null) {
      return;
    }

    (
      document.getElementById(returnFocusRef.current) ??
      document.getElementById(createActionId)
    )?.focus();
    returnFocusRef.current = null;
  }, [session]);

  // The saved version of the edited workflow, as it is now.
  const current =
    session?.kind === "edit"
      ? workflows.data?.data.find(
          (item) => item.workflowId === session.workflow.workflowId,
        )
      : undefined;

  if (session?.kind === "edit" && !session.isSeen && current) {
    setSession({ ...session, isSeen: true });
  }

  const isDeleted =
    session?.kind === "edit" &&
    (session.isNotFound || (session.isSeen && current === undefined));
  const isSaving = createWorkflow.isPending || updateWorkflow.isPending;
  const isChanged =
    session?.kind === "edit" &&
    !isSaving &&
    current !== undefined &&
    !isEqual(definitionOf(current), definitionOf(session.workflow));

  const save = (definition: Workflow.Definition) => {
    if (session === null || session.kind === "default") {
      return;
    }

    const { key } = session;

    // Errors of an earlier refusal do not apply to this definition.
    updateSession(key, (value) =>
      value.kind === "default" ? value : { ...value, serverErrors: noErrors },
    );

    const callbacks = {
      onSuccess: () => {
        updateSession(key, () => null);
      },
      onError: (error: unknown) => {
        const errors = getWorkflowValidationErrors(error);

        if (errors) {
          updateSession(key, (value) =>
            value.kind === "default"
              ? value
              : { ...value, serverErrors: errors },
          );
        } else if (isAxiosError(error) && error.response?.status === 404) {
          updateSession(key, (value) =>
            value.kind === "edit" ? { ...value, isNotFound: true } : value,
          );
          showNotification(
            notification.error(
              "Workflow not saved",
              "This workflow has been deleted.",
            ),
          );
          void workflows.refetch();
        }
      },
    };

    if (session.kind === "create") {
      createWorkflow.mutate(definition, callbacks);
    } else {
      updateWorkflow.mutate(
        { id: session.workflow.workflowId, definition },
        callbacks,
      );
    }
  };

  // The editor stays mounted, so its draft is kept.
  const keepAsNew = () => {
    if (session?.kind !== "edit") {
      return;
    }

    returnFocusRef.current = createActionId;
    setSession({
      key: session.key,
      kind: "create",
      workflow: session.workflow,
      serverErrors: noErrors,
    });
  };

  const duplicateDefault = (mediaType: Workflow.MediaType) => {
    if (session === null) {
      return;
    }

    const { key } = session;

    previewCopy.mutate(mediaType, {
      onSuccess: (workflow) => {
        // Open the unsaved copy, unless the default view was left.
        const copyKey = nextKey();
        updateSession(key, () => ({
          key: copyKey,
          kind: "create",
          workflow,
          serverErrors: noErrors,
        }));
      },
    });
  };

  const requestDelete = (workflow: Workflow.Item) => {
    const usage = workflow.usage && describeUsage(workflow.usage);

    modals.openConfirmModal({
      title: "Delete workflow?",
      children: (
        <Text size="sm">
          Delete “{workflow.name}”?{" "}
          {usage
            ? `It is used by ${usage}, which will return`
            : "Series, movies and leagues using it return"}{" "}
          to the default workflow. If it is the default workflow for new media,
          that setting returns to the default workflow too.
        </Text>
      ),
      labels: { confirm: "Delete", cancel: "Cancel" },
      confirmProps: { color: "red" },
      onConfirm: () =>
        deleteWorkflow.mutate(workflow.workflowId, {
          // It may have been deleted elsewhere.
          onError: () => void workflows.refetch(),
        }),
    });
  };

  const renderEditor = (value: Session) => {
    if (value.kind === "default") {
      return (
        workflows.data && (
          <WorkflowEditor
            key={value.key}
            readOnly
            defaults={workflows.data.default}
            languages={languages.data}
            capabilities={capabilities}
            isDuplicating={previewCopy.isPending}
            onDuplicate={duplicateDefault}
            onCancel={closeEditor}
          ></WorkflowEditor>
        )
      );
    }

    return (
      <Stack gap="md">
        {isDeleted && (
          <Alert color="danger" role="alert" title="This workflow was deleted">
            <Stack gap="xs" align="flex-start">
              <Text size="sm">
                It was removed elsewhere, so your changes cannot be saved to it.
                Keep them as a new workflow, or cancel.
              </Text>
              <Button size="xs" variant="default" onClick={keepAsNew}>
                Keep as a new workflow
              </Button>
            </Stack>
          </Alert>
        )}
        {!isDeleted && isChanged && (
          <Alert color="warning" role="status">
            This workflow was changed elsewhere. Saving replaces those changes
            with yours.
          </Alert>
        )}
        <WorkflowEditor
          key={value.key}
          workflow={value.workflow}
          languages={languages.data}
          isCreating={value.kind === "create"}
          capabilities={capabilities}
          onSave={save}
          isSaving={isSaving}
          serverErrors={value.serverErrors}
          onCancel={closeEditor}
          onDirtyChange={setDraftDirty}
        ></WorkflowEditor>
      </Stack>
    );
  };

  const renderList = () => {
    if (workflows.isLoadingError || languages.isLoadingError) {
      return (
        <Alert
          color="danger"
          role="alert"
          title="Workflows could not be loaded"
        >
          <Group justify="space-between" gap="xs">
            <Text size="sm">Check that Bazarr is running, then try again.</Text>
            <Button
              size="xs"
              variant="default"
              onClick={() => {
                void workflows.refetch();
                void languages.refetch();
              }}
            >
              Retry
            </Button>
          </Group>
        </Alert>
      );
    }

    if (workflows.data === undefined || languages.isPending) {
      return <Loader aria-label="Loading workflows"></Loader>;
    }

    return (
      <>
        {isCapabilitiesError && (
          <Text size="sm" c="dimmed">
            Which steps are available could not be checked, so no warning is
            shown.
          </Text>
        )}
        <WorkflowsList
          workflows={workflows.data.data}
          languages={languages.data}
          capabilities={capabilities}
          duplicatingId={
            duplicateWorkflow.isPending ? duplicateWorkflow.variables.id : null
          }
          deletingId={
            deleteWorkflow.isPending ? deleteWorkflow.variables : null
          }
          onCreate={openCreate}
          onViewDefault={openDefault}
          onEdit={openEdit}
          onDuplicate={(workflow) =>
            duplicateWorkflow.mutate(
              { id: workflow.workflowId },
              { onSuccess: notifyDuplicated },
            )
          }
          onDelete={requestDelete}
        ></WorkflowsList>
      </>
    );
  };

  return (
    <Layout
      name="Workflows"
      isEditorActive={session !== null}
      isToolbarHidden={session !== null}
      // The default view holds no draft, whatever the last editor left.
      isDraftDirty={isDraftDirty && session?.kind !== "default"}
      draftMessage="You have an unsaved workflow edit, are you sure you want to leave?"
    >
      {session ? (
        renderEditor(session)
      ) : (
        <>
          <Section header="Subtitle Workflows">
            <Text size="sm" c="dimmed">
              A workflow is how Bazarr gets a subtitle. Choose one for each
              series, movie or league.
            </Text>
            {renderList()}
          </Section>
          <DefaultWorkflows></DefaultWorkflows>
        </>
      )}
    </Layout>
  );
};

export default SettingsWorkflowsView;
