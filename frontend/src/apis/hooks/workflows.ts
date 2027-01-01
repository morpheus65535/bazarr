import { showNotification } from "@mantine/notifications";
import {
  QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { isAxiosError } from "axios";
import { QueryKeys } from "@/apis/queries/keys";
import api from "@/apis/raw";
import { DefaultWorkflowId } from "@/constants";
import { notification } from "@/modules/task";

const workflowsKey = [QueryKeys.System, QueryKeys.Workflows];

const invalidateWorkflows = (client: QueryClient) => {
  void client.invalidateQueries({ queryKey: workflowsKey });
};

/**
 * Read the validation errors of a refused create, update or duplicate.
 *
 * @param error - Error of the mutation.
 * @returns The errors, or `null` when the request failed for another reason.
 */
export const getWorkflowValidationErrors = (
  error: unknown,
): Workflow.ValidationError[] | null => {
  if (!isAxiosError(error) || error.response?.status !== 400) {
    return null;
  }

  const data = error.response.data as
    { errors?: Workflow.ValidationError[] } | undefined;

  return Array.isArray(data?.errors) ? data.errors : null;
};

export const useWorkflows = (options?: { refetchOnMount: "always" }) =>
  useQuery({
    ...options,
    queryKey: workflowsKey,
    queryFn: () => api.workflows.list(),
    staleTime: Infinity,
  });

export const useWorkflowCapabilities = () =>
  useQuery({
    queryKey: [...workflowsKey, QueryKeys.Capabilities],
    queryFn: () => api.workflows.capabilities(),
  });

// A 400 of create and update raises no notification: show it with
// getWorkflowValidationErrors. Nor does a 404 of update.
export const useCreateWorkflow = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: workflowsKey,
    mutationFn: (definition: Workflow.Definition) =>
      api.workflows.create(definition),
    onSuccess: () => invalidateWorkflows(client),
  });
};

export const useUpdateWorkflow = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: workflowsKey,
    mutationFn: ({
      id,
      definition,
    }: {
      id: number;
      definition: Workflow.Definition;
    }) => api.workflows.update(id, definition),
    onSuccess: () => invalidateWorkflows(client),
  });
};

export const useDeleteWorkflow = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: workflowsKey,
    mutationFn: (id: number) => api.workflows.remove(id),
    onSuccess: () => {
      // Media and default settings using it go back to the default workflow.
      for (const key of [
        QueryKeys.System,
        QueryKeys.Series,
        QueryKeys.Movies,
        QueryKeys.SportsLeagues,
      ]) {
        void client.invalidateQueries({ queryKey: [key] });
      }
    },
  });
};

// The copy of the default workflow of a media type, not saved yet.
export const usePreviewDefaultCopy = () =>
  useMutation({
    mutationFn: (mediaType: Workflow.MediaType) =>
      api.workflows.previewCopy(DefaultWorkflowId, mediaType),
  });

export const useDuplicateWorkflow = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: workflowsKey,
    mutationFn: ({
      id,
      mediaType,
    }: {
      id: number;
      mediaType?: Workflow.MediaType;
    }) => api.workflows.duplicate(id, mediaType),
    onSuccess: () => invalidateWorkflows(client),
    onError: (error) => {
      // There is no form to show these errors in.
      const errors = getWorkflowValidationErrors(error);

      if (errors) {
        showNotification(
          notification.error(
            "Duplicate failed",
            errors.map((item) => item.message).join(" "),
          ),
        );
      }
    },
  });
};
