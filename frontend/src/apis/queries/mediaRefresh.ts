import type {
  Query,
  QueryClient,
  QueryFilters,
  QueryKey,
} from "@tanstack/react-query";
import { hashKey, notifyManager, onlineManager } from "@tanstack/react-query";
import { subtitleContentsQueryKeys } from "./keys";

const mediaRefreshWindowMs = 100;
const mediaEditHoldLimitMs = 5_000;
const mediaReadWaitLimitMs = 5_000;

interface MediaRefreshQueue {
  pendingQueries: Set<Query>;
  waitingQueries: Set<Query>;
  activeEdits: Map<string, number>;
  isFlushScheduled: boolean;
}

const mediaRefreshQueues = new WeakMap<QueryClient, MediaRefreshQueue>();
const mediaRefreshRevisions = new WeakMap<Query, number>();

export const isMediaEditActive = (client: QueryClient, queryHash: string) =>
  mediaRefreshQueues.get(client)?.activeEdits.has(queryHash) ?? false;

const isSubtitleContentsQuery = ({ queryKey }: Query) =>
  subtitleContentsQueryKeys.root.every(
    (segment, index) => queryKey[index] === segment,
  );

export const getMediaRefreshRevision = (
  client: QueryClient,
  queryKey: QueryKey,
) => {
  const query = client.getQueryCache().get(hashKey(queryKey));
  return query ? (mediaRefreshRevisions.get(query) ?? 0) : 0;
};

const getMediaRefreshQueue = (client: QueryClient): MediaRefreshQueue => {
  const existingQueue = mediaRefreshQueues.get(client);
  if (existingQueue) {
    return existingQueue;
  }

  const queue: MediaRefreshQueue = {
    pendingQueries: new Set(),
    waitingQueries: new Set(),
    activeEdits: new Map(),
    isFlushScheduled: false,
  };
  mediaRefreshQueues.set(client, queue);
  return queue;
};

const isReadyToRefresh = (query: Query, queue: MediaRefreshQueue) =>
  !queue.activeEdits.has(query.queryHash) && !queue.waitingQueries.has(query);

const scheduleFlush = (client: QueryClient, queue: MediaRefreshQueue) => {
  if (
    queue.isFlushScheduled ||
    ![...queue.pendingQueries].some((query) => isReadyToRefresh(query, queue))
  ) {
    return;
  }

  queue.isFlushScheduled = true;
  window.setTimeout(() => {
    queue.isFlushScheduled = false;
    const queriesToRefresh = new Set<Query>();
    for (const query of queue.pendingQueries) {
      if (!isReadyToRefresh(query, queue)) {
        continue;
      }

      const inFlightRead =
        query.state.fetchStatus === "idle" ? undefined : query.promise;
      if (inFlightRead && !isSubtitleContentsQuery(query)) {
        // Let list reads show data even when a scan keeps sending updates.
        queue.waitingQueries.add(query);
        const resumeRefresh = () => {
          window.clearTimeout(waitTimeout);
          queue.waitingQueries.delete(query);
          scheduleFlush(client, queue);
        };
        const waitTimeout =
          query.state.data === undefined
            ? undefined
            : window.setTimeout(() => {
                if (query.promise === inFlightRead) {
                  void query.cancel({ revert: true });
                }
              }, mediaReadWaitLimitMs);
        void inFlightRead.then(resumeRefresh, resumeRefresh);
        continue;
      }

      queue.pendingQueries.delete(query);
      queriesToRefresh.add(query);
    }

    if (queriesToRefresh.size > 0) {
      void client.invalidateQueries(
        { predicate: (query) => queriesToRefresh.has(query) },
        { cancelRefetch: false },
      );
    }
  }, mediaRefreshWindowMs);
};

const invalidateMediaQuery = (query: Query, isReconnect = false) => {
  const isSubtitleContents = isSubtitleContentsQuery(query);
  if (isSubtitleContents) {
    const revision = mediaRefreshRevisions.get(query) ?? 0;
    mediaRefreshRevisions.set(query, revision + 1);
  }
  if (isSubtitleContents || (isReconnect && query.state.data !== undefined)) {
    void query.cancel({ revert: true });
  }
  query.invalidate();
};

export const prepareMediaReconnect = (
  client: QueryClient,
  filter: QueryFilters,
) => {
  const queue = getMediaRefreshQueue(client);
  // If the browser is already online, the socket reconnect won't trigger a refetch.
  const isAlreadyOnline = onlineManager.isOnline();
  notifyManager.batch(() => {
    for (const query of client.getQueryCache().findAll(filter)) {
      const isInitialRead =
        query.state.data === undefined &&
        query.state.fetchStatus !== "idle" &&
        !isSubtitleContentsQuery(query);
      invalidateMediaQuery(query, true);
      if (
        isAlreadyOnline ||
        isInitialRead ||
        queue.activeEdits.has(query.queryHash)
      ) {
        queue.pendingQueries.add(query);
        continue;
      }
      queue.pendingQueries.delete(query);
    }
  });
  scheduleFlush(client, queue);
};

export const scheduleMediaRefresh = (
  client: QueryClient,
  ...filters: QueryFilters[]
) => {
  const queries = filters.flatMap((filter) =>
    client.getQueryCache().findAll(filter),
  );
  if (queries.length === 0) {
    return;
  }

  const queue = getMediaRefreshQueue(client);
  notifyManager.batch(() => {
    for (const query of queries) {
      invalidateMediaQuery(query);
      queue.pendingQueries.add(query);
    }
  });

  scheduleFlush(client, queue);
};

export const beginMediaEdit = (
  client: QueryClient,
  queryKeys: readonly QueryKey[],
  relatedQueries: readonly QueryFilters[] = [],
) => {
  const queue = getMediaRefreshQueue(client);
  const queryHashes = queryKeys.map((queryKey) => hashKey(queryKey));
  for (const queryHash of queryHashes) {
    queue.activeEdits.set(
      queryHash,
      (queue.activeEdits.get(queryHash) ?? 0) + 1,
    );
  }

  const hold = { isActive: true };
  const releaseHold = () => {
    if (!hold.isActive) {
      return;
    }
    hold.isActive = false;

    for (const queryHash of queryHashes) {
      const editCount = queue.activeEdits.get(queryHash) ?? 0;
      if (editCount <= 1) {
        queue.activeEdits.delete(queryHash);
        continue;
      }

      queue.activeEdits.set(queryHash, editCount - 1);
    }
    scheduleFlush(client, queue);
  };

  // A stalled edit must not block live updates for the rest of the series.
  const holdTimeout = window.setTimeout(releaseHold, mediaEditHoldLimitMs);
  return (isSuccessful: boolean) => {
    if (isSuccessful) {
      scheduleMediaRefresh(
        client,
        ...queryKeys.map((queryKey) => ({ queryKey, exact: true })),
        ...relatedQueries,
      );
    }

    window.clearTimeout(holdTimeout);
    releaseHold();
  };
};
