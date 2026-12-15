import { useMemo } from "react";
import { showNotification } from "@mantine/notifications";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { QueryKeys } from "@/apis/queries/keys";
import api from "@/apis/raw";
import { notification } from "@/modules/task";
import { RouterNames } from "@/Router/RouterNames";
import { Environment } from "@/utilities";
import { setAuthenticated } from "@/utilities/event";

export const useBadges = () =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Badges],
    queryFn: () => api.badges.all(),
    refetchOnWindowFocus: "always",
    refetchInterval: 1000 * 60,
    staleTime: 1000 * 10,
  });

export const useFileSystem = (
  type: "bazarr" | "sonarr" | "radarr" | "sportarr",
  path: string,
  enabled: boolean,
) =>
  useQuery({
    queryKey: [QueryKeys.FileSystem, type, path],

    queryFn: () => {
      if (type === "bazarr") {
        return api.files.bazarr(path);
      } else if (type === "radarr") {
        return api.files.radarr(path);
      } else if (type === "sonarr") {
        return api.files.sonarr(path);
      } else if (type === "sportarr") {
        return api.files.sportarr(path);
      }

      return [];
    },

    enabled,
  });

export const useSystemSettings = () =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Settings],
    queryFn: () => api.system.settings(),
    staleTime: Infinity,
  });

export const useSystemJobs = () =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Jobs],
    queryFn: () => api.system.jobs(),
    staleTime: 30_000,
    refetchOnWindowFocus: true,
    refetchInterval: (query) => {
      const hasRunning = query.state.data?.some((j) => j.status === "running");
      return hasRunning ? 10_000 : false;
    },
  });

export const useSettingsMutation = (options?: { silent?: boolean }) => {
  const client = useQueryClient();
  const silent = options?.silent ?? false;
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Settings],
    mutationFn: (data: Record<string, unknown>) =>
      api.system.updateSettings(data),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.Series],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.Episodes],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.Movies],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.Wanted],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.SportsLeagues],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.SportsEvents],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.Badges],
      });

      // Invalidate Plex libraries when settings change (e.g., server configuration)
      void client.invalidateQueries({
        queryKey: [QueryKeys.Plex, "libraries"],
      });

      // Lets the onboarding tour advance only after the backend confirms the
      // save, rather than on the button click.
      window.dispatchEvent(new Event("bazarr-settings-saved"));

      if (!silent) {
        showNotification(
          notification.info("Settings saved", "Your changes have been saved"),
        );
      }
    },

    onError: () => {
      showNotification(
        notification.error(
          "Save failed",
          "An error occurred while saving settings",
        ),
      );
    },
  });
};

export const useServerSearch = (query: string, enabled: boolean) =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Search, query],
    queryFn: () => api.system.search(query),
    enabled,
  });

export const useSystemLogs = () =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Logs],
    queryFn: () => api.system.logs(),
    refetchOnWindowFocus: "always",
    refetchInterval: 1000 * 60,
    staleTime: 1000 * 10,
  });

export const useDeleteLogs = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Logs],
    mutationFn: () => api.system.deleteLogs(),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Logs],
      });
    },
  });
};

export const useSystemAnnouncements = () =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Announcements],
    queryFn: () => api.system.announcements(),
    refetchOnWindowFocus: "always",
    refetchInterval: 1000 * 60,
    staleTime: 1000 * 10,
  });

export const useSystemAnnouncementsAddDismiss = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Announcements],

    mutationFn: (param: { hash: string }) => {
      const { hash } = param;
      return api.system.addAnnouncementsDismiss(hash);
    },

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Announcements],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Badges],
      });
    },
  });
};

export const useSystemTasks = () =>
  useQuery({
    queryKey: [QueryKeys.System, QueryKeys.Tasks],
    queryFn: () => api.system.tasks(),
    refetchOnWindowFocus: "always",
    refetchInterval: 1000 * 60,
    staleTime: 1000 * 10,
  });

export const useRunTask = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Tasks],
    mutationFn: (id: string) => api.system.runTask(id),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Tasks],
      });

      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Backups],
      });
    },
  });
};

export const useSystemBackups = () =>
  useQuery({
    queryKey: [QueryKeys.System, "backups"],
    queryFn: () => api.system.backups(),
  });

export const useCreateBackups = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Backups],
    mutationFn: () => api.system.createBackups(),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Backups],
      });
    },
  });
};

export const useUploadBackups = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Backups],
    mutationFn: (file: File) => api.system.uploadBackups(file),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Backups],
      });
      showNotification(
        notification.success(
          "Backup uploaded",
          "The backup can now be restored from the backups list",
        ),
      );
    },
  });
};

export const useRestoreBackups = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Backups],
    mutationFn: (filename: string) => api.system.restoreBackups(filename),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Backups],
      });
    },
  });
};

export const useDeleteBackups = () => {
  const client = useQueryClient();
  return useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Backups],
    mutationFn: (filename: string) => api.system.deleteBackups(filename),

    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: [QueryKeys.System, QueryKeys.Backups],
      });
    },
  });
};

export const useSystemStatus = () =>
  useQuery({
    queryKey: [QueryKeys.System, "status"],
    queryFn: () => api.system.status(),
  });

export const useSystemHealth = () =>
  useQuery({
    queryKey: [QueryKeys.System, "health"],
    queryFn: () => api.system.health(),
  });

export const useSystemReleases = () =>
  useQuery({
    queryKey: [QueryKeys.System, "releases"],
    queryFn: () => api.system.releases(),
  });

/**
 * Parse a URL against a base, returning `undefined` instead of throwing.
 *
 * @param value - URL or path to parse.
 * @param base - Base URL used to resolve relative values.
 * @returns The parsed URL, or `undefined` when parsing fails.
 */
const parseUrlOrUndefined = (value: string, base: string): URL | undefined => {
  try {
    return new URL(value, base);
  } catch {
    return undefined;
  }
};

/**
 * Resolve a post-login `returnTo` value to a same-origin path.
 *
 * The value is parsed with the URL constructor so browser normalization
 * (backslashes becoming slashes, tabs and newlines being stripped) is applied
 * before the origin is checked. Anything that would leave the current origin,
 * or that points back to the login page, is rejected.
 *
 * @param returnTo - Raw `returnTo` query parameter, or `null` when absent.
 * @returns The normalized same-origin path including query and hash, or
 * `undefined` when the value is missing or unsafe.
 */
export const resolveSafeReturnPath = (
  returnTo: string | null,
): string | undefined => {
  if (!returnTo || !returnTo.startsWith("/")) {
    return undefined;
  }

  const currentOrigin = window.location.origin;
  const target = parseUrlOrUndefined(returnTo, currentOrigin);
  if (
    !target ||
    target.origin !== currentOrigin ||
    target.pathname === RouterNames.Auth
  ) {
    return undefined;
  }

  return `${target.pathname}${target.search}${target.hash}`;
};

export const useSystem = () => {
  const client = useQueryClient();
  const { mutate: logout, isPending: isLoggingOut } = useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Actions],
    mutationFn: () => api.system.logout(),

    onSuccess: () => {
      setAuthenticated(false);
      client.clear();
    },
  });

  const { mutate: login, isPending: isLoggingIn } = useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Actions],

    mutationFn: (param: { username: string; password: string }) =>
      api.system.login(param.username, param.password),

    onSuccess: () => {
      const params = new URLSearchParams(window.location.search);
      const safeReturnTo = resolveSafeReturnPath(params.get("returnTo"));

      const redirectUrl = safeReturnTo
        ? `${Environment.baseUrl}${safeReturnTo}`
        : `${Environment.baseUrl}/`;

      window.location.replace(redirectUrl);
    },
  });

  const { mutate: shutdown, isPending: isShuttingDown } = useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Actions],
    mutationFn: () => api.system.shutdown(),

    onSuccess: () => {
      client.clear();
    },
  });

  const { mutate: restart, isPending: isRestarting } = useMutation({
    mutationKey: [QueryKeys.System, QueryKeys.Actions],
    mutationFn: () => api.system.restart(),

    onSuccess: () => {
      client.clear();
    },
  });

  return useMemo(
    () => ({
      logout,
      shutdown,
      restart,
      login,
      isMutating: isLoggingOut || isShuttingDown || isRestarting || isLoggingIn,
      isLoggingIn,
    }),
    [
      isLoggingIn,
      isLoggingOut,
      isRestarting,
      isShuttingDown,
      login,
      logout,
      restart,
      shutdown,
    ],
  );
};

export const useSystemWebhookTestMutation = () =>
  useMutation({
    mutationFn: () => api.system.testWebhook(),
  });

export const useLapseTestMutation = () =>
  useMutation({
    mutationFn: (data: { url: string; path: string }) =>
      api.system.testLapse(data.url, data.path),
  });

export const useOpenAICompatibleTranslatorTestMutation = () =>
  useMutation({
    mutationFn: (data: {
      baseUrl: string;
      model: string;
      apiKey: string;
      timeout: number;
    }) => api.system.testOpenAICompatibleTranslator(data),
  });
