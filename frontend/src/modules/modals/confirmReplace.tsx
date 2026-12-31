import { Text } from "@mantine/core";
import { modals } from "@mantine/modals";

/**
 * Asks whether an existing subtitles file may be replaced.
 *
 * @param name The name of the existing file.
 * @returns True when the user chose Replace, false when the dialog was cancelled or closed.
 */
export const confirmReplace = (name: string): Promise<boolean> =>
  new Promise((resolve) => {
    modals.openConfirmModal({
      title: "Replace subtitles?",
      children: <Text size="sm">{name} already exists. Replace it?</Text>,
      labels: { confirm: "Replace", cancel: "Cancel" },
      confirmProps: { color: "danger" },
      // onConfirm runs before the modal closes, so a later onClose cannot change the answer.
      onConfirm: () => resolve(true),
      onCancel: () => resolve(false),
      onClose: () => resolve(false),
    });
  });
