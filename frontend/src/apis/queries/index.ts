import { QueryClient } from "@tanstack/react-query";
import { isMediaEditActive } from "./mediaRefresh";

const queryClient: QueryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      refetchOnReconnect: ({ queryHash }) =>
        !isMediaEditActive(queryClient, queryHash),
      retry: false,
      staleTime: 1000 * 60,
      networkMode: "offlineFirst",
      placeholderData: (previousData: object) => previousData,
    },
    mutations: {
      networkMode: "offlineFirst",
    },
  },
});

export default queryClient;
