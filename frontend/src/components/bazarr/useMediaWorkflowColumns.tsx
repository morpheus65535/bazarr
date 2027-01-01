import { useMemo } from "react";
import { useWorkflowOptions } from "@/components/forms/workflowOptions";
import { AppColumnDef as ColumnDef } from "@/components/tables/features";

/**
 * The workflow column of a media table, as an empty or single column list. It
 * is left out while no custom workflow exists.
 */
export const useMediaWorkflowColumns = <
  T extends { workflowId?: number },
>(): ColumnDef<T>[] => {
  const { options } = useWorkflowOptions();

  return useMemo<ColumnDef<T>[]>(
    () =>
      options.length > 1
        ? [
            {
              header: "Workflow",
              accessorKey: "workflowId",
              cell: ({ row: { original } }) =>
                options.find((option) => option.value === original.workflowId)
                  ?.label ?? "",
            },
          ]
        : [],
    [options],
  );
};
