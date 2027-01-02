import { vi } from "vitest";
import queryClient from "@/apis/queries";
import { historyQueryKeys, QueryKeys } from "@/apis/queries/keys";
import { createDefaultReducer } from "./reducer";

describe("workflow socket events", () => {
  it.each(["update", "delete"] as const)(
    "refreshes workflows and histories on %s",
    (action) => {
      const invalidate = vi
        .spyOn(queryClient, "invalidateQueries")
        .mockResolvedValue();
      const reducer = createDefaultReducer().find(
        (item) => item.key === "workflows",
      );

      const handler = reducer?.[action] as
        ((ids: number[]) => void) | undefined;
      handler?.([1]);

      for (const queryKey of [
        [QueryKeys.System, QueryKeys.Workflows],
        historyQueryKeys.episodes,
        historyQueryKeys.movies,
        [QueryKeys.SportsLeagues, QueryKeys.SportsEvents, QueryKeys.History],
      ]) {
        expect(invalidate).toHaveBeenCalledWith({ queryKey });
      }

      invalidate.mockRestore();
    },
  );
});
