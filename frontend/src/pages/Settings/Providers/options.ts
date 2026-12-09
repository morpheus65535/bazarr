import { SelectorOption } from "@/components";

export const translatorOption: SelectorOption<string>[] = [
  {
    label: "Google Translate",
    value: "google_translate",
  },
  {
    label: "Gemini",
    value: "gemini",
  },
  {
    label: "Lingarr",
    value: "lingarr",
  },
  {
    label: "OpenAI-compatible API",
    value: "openai_compatible",
  },
  {
    label: "LibreTranslate",
    value: "libretranslate",
  },
];

export const antiCaptchaOption: SelectorOption<string>[] = [
  {
    label: "Anti-Captcha",
    value: "anti-captcha",
  },
  {
    label: "Death by Captcha",
    value: "death-by-captcha",
  },
  {
    label: "CaptchaAI",
    value: "captchaai",
  },
];

export const normalizeTranslatorKey = (value?: string | null): string => {
  const trimmed = (value ?? "").trim().toLowerCase();
  if (!trimmed) {
    return "";
  }
  if (trimmed === "google") {
    return "google_translate";
  }
  if (
    trimmed === "openai" ||
    trimmed === "deepseek" ||
    trimmed === "opencode"
  ) {
    return "openai_compatible";
  }
  if (trimmed === "libre_translate") {
    return "libretranslate";
  }
  return trimmed;
};

export const postTranslationModeOptions: SelectorOption<string>[] = [
  {
    label: "Reuse Global Custom Post-Processing Command",
    value: "global",
  },
  {
    label: "Use Custom Post-Translation Command",
    value: "custom",
  },
];
