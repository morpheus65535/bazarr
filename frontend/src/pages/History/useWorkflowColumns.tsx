import { useMemo } from "react";
import { useWorkflows } from "@/apis/hooks/workflows";
import { AppColumnDef as ColumnDef } from "@/components/tables/features";
import { DefaultWorkflowId } from "@/constants";
import WorkflowCell from "./WorkflowCell";

/**
 * The workflow column of a history table, as an empty or single column list.
 *
 * It is left out while only the default workflow is in play: no custom workflow
 * exists and no entry of the page refers to one.
 */
export const useWorkflowColumns = <T extends History.Base>(
  entries: T[] | undefined,
): ColumnDef<T>[] => {
  const { data: workflows } = useWorkflows();

  const isShown =
    (workflows?.data.length ?? 0) > 0 ||
    (entries ?? []).some(
      ({ workflowId }) =>
        typeof workflowId === "number" && workflowId !== DefaultWorkflowId,
    );

  return useMemo<ColumnDef<T>[]>(
    () =>
      isShown
        ? [
            {
              header: "Workflow",
              accessorKey: "workflowName",
              cell: ({ row: { original } }) => (
                <WorkflowCell entry={original}></WorkflowCell>
              ),
            },
          ]
        : [],
    [isShown],
  );
};
