import { useMemo } from "react";
import { useWorkflows } from "@/apis/hooks";
import { SelectorOption } from "@/components/inputs";
import { DefaultWorkflowId } from "@/constants";

// The default workflow is offered even before (or without) the list. An unknown
// current id keeps an entry, so the selector never shows another workflow.
export const useWorkflowOptions = (currentId?: number) => {
  const { data, isError } = useWorkflows();

  const options = useMemo(() => {
    const result: SelectorOption<number>[] = [
      {
        value: DefaultWorkflowId,
        label: data?.default.series.name ?? "Default workflow",
      },
      ...(data?.data ?? []).map((v) => ({
        value: v.workflowId,
        label: v.name,
      })),
    ];

    if (currentId !== undefined && !result.some((v) => v.value === currentId)) {
      result.push({ value: currentId, label: "Current workflow" });
    }

    return result;
  }, [data, currentId]);

  return { options, isUnavailable: isError && data === undefined };
};
