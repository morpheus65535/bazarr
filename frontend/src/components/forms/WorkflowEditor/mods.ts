import { colorOptions } from "@/pages/Settings/SubtitleProcessing/options";

// Modifications that are switched on or off, as in the subtitle processing
// settings. The color is chosen apart.
export const modOptions = [
  { value: "remove_HI", label: "Remove hearing impaired" },
  { value: "remove_tags", label: "Remove tags" },
  { value: "emoji", label: "Remove emoji" },
  { value: "OCR_fixes", label: "OCR fixes" },
  { value: "common", label: "Common fixes" },
  { value: "fix_uppercase", label: "Fix uppercase" },
  { value: "reverse_rtl", label: "Reverse RTL" },
];

export const toggledMods = new Set(modOptions.map((option) => option.value));
export const isColor = (mod: string) => mod.startsWith("color");

/**
 * Name a modification for display.
 *
 * @param mod - Modification as stored.
 * @returns Its label, or the stored text when unknown.
 */
export const modLabel = (mod: string): string =>
  modOptions.find((option) => option.value === mod)?.label ??
  (isColor(mod)
    ? `Color: ${colorOptions.find((option) => option.value === mod)?.label ?? mod}`
    : mod);

// Keep the order and the unknown modifications of the list.
export const withToggles = (
  mods: readonly string[],
  checked: readonly string[],
) => [
  ...mods.filter((mod) => !toggledMods.has(mod) || checked.includes(mod)),
  ...checked.filter((mod) => !mods.includes(mod)),
];

export const withColor = (mods: readonly string[], color: string | null) => {
  const index = mods.findIndex(isColor);

  if (color === null) {
    return mods.filter((mod) => !isColor(mod));
  }

  return index === -1
    ? [...mods, color]
    : mods.map((mod, position) => (position === index ? color : mod));
};
