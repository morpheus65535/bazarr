import { notifications } from "@mantine/notifications";
import { fireEvent, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Mock, vi, vitest } from "vitest";
import {
  useLanguages,
  useOpenAICompatibleTranslatorTestMutation,
  useSettingsMutation,
  useSystemSettings,
} from "@/apis/hooks";
import { customRender, screen } from "@/tests";
import SettingsProvidersTranslationView from "./Translation";

vi.mock("@/apis/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/apis/hooks")>();
  return {
    ...actual,
    useSystemSettings: vitest.fn(),
    useSettingsMutation: vitest.fn(),
    useOpenAICompatibleTranslatorTestMutation: vitest.fn(),
    useLanguages: vitest.fn(),
  };
});

vi.mock("@mantine/notifications", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@mantine/notifications")>();
  return {
    ...actual,
    notifications: {
      ...actual.notifications,
      show: vitest.fn(),
    },
  };
});

const mockedUseSystemSettings = useSystemSettings as Mock;
const mockedUseSettingsMutation = useSettingsMutation as Mock;
const mockedUseOpenAICompatibleTranslatorTestMutation =
  useOpenAICompatibleTranslatorTestMutation as Mock;
const mockedNotificationsShow = notifications.show as Mock;
const mockedUseLanguages = useLanguages as Mock;

const baseSettings = {
  general: {
    theme: "auto",
    instance_name: "Bazarr",
    postprocessing_cmd: "/scripts/global.sh {{subtitles}}",
  },
  translator: {
    translator_type: "gemini",
    fallback_translators: [],
    gemini_keys: ["key1"],
    lingarr_url: "http://lingarr:9876",
    lingarr_token: "",
    lingarr_timeout: 1920,
    openai_base_url: "",
    openai_api_key: "",
    openai_model: "",
    openai_batch_size: 12,
    openai_timeout: 180,
    translate_fallback_enabled: false,
    translate_fallback_source_language: "en",
    libretranslate_url: "http://localhost:5000",
    libretranslate_api_key: "",
    libretranslate_batch_size: 50,
    use_postprocessing: false,
    postprocessing_mode: "global",
    postprocessing_cmd: "",
    auto_translate_pairs: ["en:es"],
    auto_translate_manual_enabled: true,
    auto_translate_on_import: false,
    auto_translate_original_format: true,
  },
} as unknown as Settings;

const openAISettings = {
  ...baseSettings,
  translator: {
    ...baseSettings.translator,
    translator_type: "openai_compatible",
    openai_base_url: "http://localhost:1234/v1",
    openai_model: "local-model",
    openai_api_key: "test-key",
    openai_timeout: 45,
  },
} as unknown as Settings;

const mockTestTranslator = vitest.fn();

const setupMocks = (overrides?: Partial<Settings>) => {
  mockedUseSystemSettings.mockReturnValue({
    data: {
      ...baseSettings,
      ...overrides,
      translator: {
        ...baseSettings.translator,
        ...(overrides?.translator ?? {}),
      },
    } as Settings,
    isLoading: false,
    isRefetching: false,
  });
  mockedUseSettingsMutation.mockReturnValue({
    mutate: vi.fn(),
    isPending: false,
  });
  mockedUseOpenAICompatibleTranslatorTestMutation.mockReturnValue({
    mutateAsync: mockTestTranslator,
    isPending: false,
  });
  mockedUseLanguages.mockReturnValue({
    data: [
      { code2: "en", code3: "eng", name: "English", enabled: true },
      { code2: "es", code3: "spa", name: "Spanish", enabled: true },
      { code2: "fr", code3: "fra", name: "French", enabled: true },
    ],
  });
};

const renderPage = (overrides?: Partial<Settings>) => {
  setupMocks(overrides);
  return customRender(<SettingsProvidersTranslationView />);
};

describe("SettingsProvidersTranslationView", () => {
  beforeEach(() => {
    vitest.clearAllMocks();
  });

  it("renders the Translating, Automatic Translation, and Post-Translation Processing headers", () => {
    renderPage();

    expect(
      screen.getByRole("heading", { name: "Translating" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Automatic Translation" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Post-Translation Processing" }),
    ).toBeInTheDocument();
  });

  it("should sanitize Gemini API keys when removing a chip", async () => {
    renderPage();

    const chipInput = screen.getByRole("combobox", {
      name: "Gemini API keys",
    });

    await userEvent.click(chipInput);
    await userEvent.keyboard("{Backspace}");

    expect(screen.queryByText("key1")).not.toBeInTheDocument();
  });

  it("should trim whitespace when adding a Gemini API key", async () => {
    renderPage();

    const chipInput = screen.getByRole("combobox", {
      name: "Gemini API keys",
    });

    await userEvent.type(chipInput, "  key2  ");
    await userEvent.keyboard("{Enter}");

    expect(screen.getByText("key2")).toBeInTheDocument();
  });

  it("tests the OpenAI-compatible translator with the current settings", async () => {
    mockTestTranslator.mockResolvedValueOnce({
      success: true,
      message: "Connection successful. Test translation: Bonjour",
    });
    renderPage(openAISettings);

    await userEvent.click(
      screen.getByRole("button", { name: "Test Connection" }),
    );

    expect(mockTestTranslator).toHaveBeenCalledWith({
      baseUrl: "http://localhost:1234/v1",
      model: "local-model",
      apiKey: "test-key",
      timeout: 45,
    });
    expect(mockedNotificationsShow).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "Connection successful",
        message: "Connection successful. Test translation: Bonjour",
        color: "success",
      }),
    );
  });

  it("shows the endpoint error returned by the connection test", async () => {
    mockTestTranslator.mockResolvedValueOnce({
      success: false,
      message: "Authentication failed; check the API key",
    });
    renderPage(openAISettings);

    await userEvent.click(
      screen.getByRole("button", { name: "Test Connection" }),
    );

    expect(mockedNotificationsShow).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "Connection failed",
        message: "Authentication failed; check the API key",
        color: "danger",
      }),
    );
  });

  it("disables the connection test when its URL or model is missing", () => {
    renderPage({
      ...openAISettings,
      translator: {
        ...openAISettings.translator,
        openai_base_url: "",
      },
    } as Settings);

    expect(
      screen.getByRole("button", { name: "Test Connection" }),
    ).toBeDisabled();
  });

  it("allows independent manual and import triggers and adding/removing language pairs", async () => {
    renderPage({
      translator: {
        ...baseSettings.translator,
        auto_translate_pairs: [],
      },
    });

    const manualSwitch = screen.getByRole("switch", {
      name: /Enable On-Demand Auto-Translation/i,
    });
    const importSwitch = screen.getByRole("switch", {
      name: /Auto-Translate on Media Import/i,
    });

    expect(manualSwitch).toBeChecked();
    expect(importSwitch).not.toBeChecked();

    await userEvent.click(importSwitch);
    expect(importSwitch).toBeChecked();
    expect(manualSwitch).toBeChecked();

    const sourceInput = screen.getByPlaceholderText("Select source language");
    const targetInput = screen.getByPlaceholderText("Select target language");
    const addPairBtn = screen.getByRole("button", { name: /Add Pair/i });

    expect(addPairBtn).toBeDisabled();

    await userEvent.click(sourceInput);
    fireEvent.click(
      screen.getAllByRole("option", { hidden: true, name: "English (en)" })[0],
    );
    await userEvent.click(targetInput);
    fireEvent.click(
      screen.getAllByRole("option", { hidden: true, name: "Spanish (es)" })[1],
    );

    expect(addPairBtn).toBeEnabled();
    await userEvent.click(addPairBtn);

    expect(
      screen.getByRole("button", { name: "Remove pair en:es" }),
    ).toBeInTheDocument();

    const removeBtn = screen.getByRole("button", {
      name: "Remove pair en:es",
    });
    await userEvent.click(removeBtn);

    expect(
      screen.queryByRole("button", { name: "Remove pair en:es" }),
    ).not.toBeInTheDocument();
  });

  it("switches between global and custom post-translation command modes", async () => {
    renderPage({
      translator: {
        ...baseSettings.translator,
        use_postprocessing: true,
        postprocessing_mode: "global",
      },
    });

    expect(
      screen.getByText(/Reuses the global command configured under/i),
    ).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: "Post-Translation Command" }),
    ).not.toBeInTheDocument();

    const modeSelector = screen.getByLabelText("Command Source", {
      selector: "input",
    });
    await userEvent.click(modeSelector);
    fireEvent.click(
      screen.getByRole("option", {
        hidden: true,
        name: "Use Custom Post-Translation Command",
      }),
    );

    expect(
      screen.getByRole("textbox", { name: "Post-Translation Command" }),
    ).toBeVisible();
    expect(screen.getByText("subtitles_language_code2")).toBeVisible();
  });

  it("manages ordered fallback translators and reveals provider configs for configured fallbacks", async () => {
    renderPage({
      translator: {
        ...baseSettings.translator,
        translator_type: "lingarr",
        fallback_translators: [],
        lingarr_url: "http://lingarr:9876",
        gemini_model: "gemini-2.0-flash",
      },
    });

    expect(
      screen.getByRole("textbox", { name: "Lingarr endpoint" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: "Gemini model" }),
    ).not.toBeInTheDocument();

    const fallbackInput = screen.getByLabelText("Fallback Translator", {
      selector: "input",
    });
    const addBtn = screen.getByRole("button", { name: /Add Fallback/i });
    expect(addBtn).toBeDisabled();

    await userEvent.click(fallbackInput);
    const fallbackDropdown = screen.getByRole("listbox", {
      hidden: true,
      name: "Fallback Translator",
    });

    // Primary provider ("Lingarr") is excluded from fallback candidates
    expect(
      within(fallbackDropdown).queryByRole("option", {
        hidden: true,
        name: "Lingarr",
      }),
    ).not.toBeInTheDocument();

    fireEvent.click(
      within(fallbackDropdown).getByRole("option", {
        hidden: true,
        name: "Google Translate",
      }),
    );
    expect(addBtn).toBeEnabled();
    await userEvent.click(addBtn);

    expect(screen.getByText("#1")).toBeInTheDocument();

    await userEvent.click(fallbackInput);
    fireEvent.click(
      within(fallbackDropdown).getByRole("option", {
        hidden: true,
        name: "Gemini",
      }),
    );
    await userEvent.click(addBtn);

    expect(screen.getByText("#2")).toBeInTheDocument();
    // Adding Gemini as fallback reveals Gemini configuration inputs alongside Lingarr
    expect(screen.getByRole("textbox", { name: "Gemini model" })).toBeVisible();
    expect(
      screen.getByRole("textbox", { name: "Lingarr endpoint" }),
    ).toBeVisible();

    // Move Gemini up to become priority #1
    await userEvent.click(
      screen.getByRole("button", { name: "Move Gemini up" }),
    );
    expect(
      screen.getByRole("button", { name: "Move Gemini up" }),
    ).toBeDisabled();

    await userEvent.click(
      screen.getByRole("button", { name: "Remove fallback Google Translate" }),
    );
    expect(screen.queryByText("#2")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Remove fallback Gemini" }),
    ).toBeInTheDocument();
  });

  it("allows adding and removing an auto-detect source pair without exposing auto as a target", async () => {
    renderPage({
      translator: {
        ...baseSettings.translator,
        auto_translate_pairs: [],
      },
    });

    const sourceInput = screen.getByPlaceholderText("Select source language");
    const targetInput = screen.getByPlaceholderText("Select target language");
    const addPairBtn = screen.getByRole("button", { name: /Add Pair/i });

    await userEvent.click(sourceInput);
    const sourceDropdown = screen.getByRole("listbox", {
      hidden: true,
      name: "Source Language",
    });
    fireEvent.click(
      within(sourceDropdown).getByRole("option", {
        hidden: true,
        name: "Auto-detect (any language)",
      }),
    );

    await userEvent.click(targetInput);
    const targetDropdown = screen.getByRole("listbox", {
      hidden: true,
      name: "Target Language",
    });
    expect(
      within(targetDropdown).queryByRole("option", {
        hidden: true,
        name: "Auto-detect (any language)",
      }),
    ).not.toBeInTheDocument();

    fireEvent.click(
      within(targetDropdown).getByRole("option", {
        hidden: true,
        name: "Spanish (es)",
      }),
    );

    expect(addPairBtn).toBeEnabled();
    await userEvent.click(addPairBtn);

    expect(screen.getByText("Auto-detect (auto)")).toBeInTheDocument();
    const removeBtn = screen.getByRole("button", {
      name: "Remove pair auto:es",
    });
    expect(removeBtn).toBeInTheDocument();
    await userEvent.click(removeBtn);
    expect(
      screen.queryByRole("button", { name: "Remove pair auto:es" }),
    ).not.toBeInTheDocument();
  });

  it("reveals OpenAI-compatible configuration fields when added as fallback alongside primary Lingarr", async () => {
    renderPage({
      translator: {
        ...baseSettings.translator,
        translator_type: "lingarr",
        fallback_translators: [],
        lingarr_url: "http://lingarr:9876",
        openai_model: "deepseek-v4.1-flash-free",
      },
    });

    expect(
      screen.getByRole("textbox", { name: "Lingarr endpoint" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: "OpenAI-compatible Base URL" }),
    ).not.toBeInTheDocument();

    const fallbackInput = screen.getByLabelText("Fallback Translator", {
      selector: "input",
    });
    const addBtn = screen.getByRole("button", { name: /Add Fallback/i });

    await userEvent.click(fallbackInput);
    const fallbackDropdown = screen.getByRole("listbox", {
      hidden: true,
      name: "Fallback Translator",
    });
    fireEvent.click(
      within(fallbackDropdown).getByRole("option", {
        hidden: true,
        name: "OpenAI-compatible API",
      }),
    );
    await userEvent.click(addBtn);

    expect(
      screen.getByRole("textbox", { name: "OpenAI-compatible Base URL" }),
    ).toBeVisible();
    expect(
      screen.getByLabelText("OpenAI-compatible API Key", { selector: "input" }),
    ).toBeVisible();
    expect(
      screen.getByRole("textbox", { name: "OpenAI-compatible Model" }),
    ).toBeVisible();
    expect(
      screen.getByLabelText("OpenAI-compatible Batch Size", {
        selector: "input",
      }),
    ).toBeVisible();
    expect(
      screen.getByText(/https:\/\/opencode\.ai\/inference\/openai\/v1/),
    ).toBeVisible();
    expect(screen.getByText(/https:\/\/api\.deepseek\.com\/v1/)).toBeVisible();
    expect(
      screen.getByRole("textbox", { name: "Lingarr endpoint" }),
    ).toBeVisible();
  });

  it("reveals LibreTranslate URL, optional API key, and batch size when added as fallback", async () => {
    renderPage({
      translator: {
        ...baseSettings.translator,
        translator_type: "google_translate",
        fallback_translators: [],
        libretranslate_url: "http://libretranslate:5000",
      },
    });

    expect(
      screen.queryByRole("textbox", { name: "LibreTranslate URL" }),
    ).not.toBeInTheDocument();

    const fallbackInput = screen.getByLabelText("Fallback Translator", {
      selector: "input",
    });
    const addBtn = screen.getByRole("button", { name: /Add Fallback/i });

    await userEvent.click(fallbackInput);
    const fallbackDropdown = screen.getByRole("listbox", {
      hidden: true,
      name: "Fallback Translator",
    });
    fireEvent.click(
      within(fallbackDropdown).getByRole("option", {
        hidden: true,
        name: "LibreTranslate",
      }),
    );
    await userEvent.click(addBtn);

    expect(
      screen.getByRole("textbox", { name: "LibreTranslate URL" }),
    ).toBeVisible();
    expect(
      screen.getByLabelText("LibreTranslate API Key (optional)", {
        selector: "input",
      }),
    ).toBeVisible();
    expect(
      screen.getByLabelText("LibreTranslate Batch Size", {
        selector: "input",
      }),
    ).toBeVisible();
  });
});
