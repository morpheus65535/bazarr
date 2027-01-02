import { LanguageNameResolver } from "@/utilities/languages";

// Plain-language descriptions of a subtitle workflow, shared by the workflow
// editor cards and its summary panel. They describe the configuration only.

// What the editor and the summary read from an attempt. The two read-only
// fields come with the default workflow only.
export type DescribedAttempt = Workflow.AttemptDefinition &
  Pick<Workflow.Attempt, "whisperLastResort" | "onlyIfNoSourceFrom">;

export interface DescribedWorkflow {
  attempts: readonly DescribedAttempt[];
  finalSteps: readonly Workflow.FinalStep[];
}

export interface SettingLink {
  label: string;
  to: string;
}

export const allTriggers: readonly Workflow.Trigger[] = [
  "scheduled",
  "import",
  "manual",
];

export const sourceLabels: Record<Workflow.SourceType, string> = {
  providers: "Subtitle providers",
  embedded: "Embedded subtitles",
  whisper: "Whisper",
  existing: "An existing subtitle",
};

export const sourceDescriptions: Record<Workflow.SourceType, string> = {
  providers:
    "Search your online providers and keep the best match above the minimum score.",
  embedded: "Extract a matching subtitle track from the video file.",
  whisper:
    "Generate from the audio with Whisper, in the spoken language or translated to English.",
  existing: "Translate a subtitle you already have in another language.",
};

// The providers source of the default workflow keeps the embedded subtitles
// and Whisper providers.
export const defaultProvidersDescription =
  "Search your enabled providers, including embedded subtitles and Whisper when they are enabled, and keep the best match above the minimum score.";

export const stepLabels: Record<Workflow.TransformType, string> = {
  translate: "Translate",
  sync: "Synchronize",
  mods: "Modify",
  command: "Run command",
};

export const triggerLabels: Record<Workflow.Trigger, string> = {
  scheduled: "Scheduled searches",
  import: "Imports",
  manual: "Manual searches",
};

const triggerPhrases: Record<Workflow.Trigger, string> = {
  scheduled: "scheduled searches",
  import: "imports",
  manual: "manual searches",
};

const triggerShortLabels: Record<Workflow.Trigger, string> = {
  scheduled: "Scheduled",
  import: "Import",
  manual: "Manual",
};

const skippedAttempt = "This attempt will be skipped.";
const existingSourceRule =
  "A subtitle you already have in the source language is translated instead of getting a new one.";
const skippedStep = "This step will be skipped.";
const noSourceLanguage = "No source language is selected for the translation.";

/**
 * Join words as a sentence does: "a, b and c".
 *
 * @param words - Words to join.
 * @param conjunction - Word before the last one.
 * @returns The joined words.
 */
export const joinWords = (
  words: readonly string[],
  conjunction: string = "and",
): string => {
  if (words.length <= 1) {
    return words.join("");
  }

  return `${words.slice(0, -1).join(", ")} ${conjunction} ${words[words.length - 1]}`;
};

const capitalize = (text: string): string =>
  text.length === 0 ? text : `${text[0].toUpperCase()}${text.slice(1)}`;

const plural = (count: number, word: string): string =>
  `${count} ${word}${count === 1 ? "" : "s"}`;

export const hasAllTriggers = (triggers: readonly Workflow.Trigger[]) =>
  allTriggers.every((trigger) => triggers.includes(trigger));

// Triggers in their usual order, whatever the order of the definition.
const orderedTriggers = (triggers: readonly Workflow.Trigger[]) =>
  allTriggers.filter((trigger) => triggers.includes(trigger));

export const translateStepOf = (
  attempt: Pick<Workflow.AttemptDefinition, "transforms">,
): Workflow.TranslateStep | undefined =>
  attempt.transforms.find(
    (step): step is Workflow.TranslateStep => step.type === "translate",
  );

/**
 * Name the language a translate step translates from.
 *
 * @param step - Translate step.
 * @param resolveLanguageName - Code to name lookup.
 * @param defaultSource - Global fallback source language, when known.
 * @returns The language name, or a description of the default one.
 */
export const translationSourceName = (
  step: Workflow.TranslateStep,
  resolveLanguageName: LanguageNameResolver,
  defaultSource: string | null | undefined,
): string => {
  if (step.from !== null) {
    return resolveLanguageName(step.from);
  }

  return defaultSource
    ? resolveLanguageName(defaultSource)
    : "the default source language";
};

// What a synchronization aligns to, as chosen in the subtitle processing
// settings. Same rules for both engines.
const describeSync = (subsync: Settings.Subsync | undefined): string => {
  if (subsync === undefined) {
    return "Realign the timing of the subtitle.";
  }

  const realign = "Realign the timing with";

  if (subsync.force_audio) {
    return subsync.use_original_language
      ? `${realign} the original language audio track.`
      : `${realign} the audio track.`;
  }

  const fallback =
    "the embedded subtitles, or the audio track if there are none";

  return subsync.use_original_language || subsync.auto_use_original_language
    ? `${realign} the original language audio track. Without one, it uses ${fallback}.`
    : `${realign} ${fallback}.`;
};

/**
 * Describe what a step does, in one sentence.
 *
 * @param step - Transform or final step.
 * @param resolveLanguageName - Code to name lookup.
 * @param defaultSource - Global fallback source language, when known.
 * @param subsync - Synchronization settings, when known.
 * @returns The sentence.
 */
export const describeStep = (
  step: Workflow.Transform,
  resolveLanguageName: LanguageNameResolver,
  defaultSource?: string | null,
  subsync?: Settings.Subsync,
): string => {
  switch (step.type) {
    case "translate":
      return `Translate from ${translationSourceName(step, resolveLanguageName, defaultSource)} to the wanted language.`;
    case "sync":
      return describeSync(subsync);
    case "mods":
      return "Apply the selected subtitle modifications.";
    case "command":
      return "Run your custom command on the file.";
  }
};

const thresholdPhrase = (
  value: number,
  operator: Workflow.ScoreOperator,
): string => (operator === "lt" ? `below ${value}%` : `${value}% or lower`);

export const hasScoreCondition = (condition: Workflow.ScoreCondition) =>
  condition.episode !== null || condition.movie !== null;

/**
 * Describe the score condition of a step, as the end of a sentence.
 *
 * @param condition - Score condition.
 * @returns "if the score is 90% or lower for episodes and sports", or `null`
 *   without a condition.
 */
export const scoreConditionPhrase = (
  condition: Workflow.ScoreCondition,
): string | null => {
  const parts: string[] = [];

  if (condition.episode !== null) {
    parts.push(
      `${thresholdPhrase(condition.episode, condition.operator)} for episodes and sports`,
    );
  }

  if (condition.movie !== null) {
    parts.push(
      `${thresholdPhrase(condition.movie, condition.operator)} for movies`,
    );
  }

  return parts.length === 0 ? null : `if the score is ${joinWords(parts)}`;
};

/**
 * Describe the score condition of a step as a sentence.
 *
 * @param condition - Score condition.
 * @returns The sentence, also when there is no condition.
 */
export const describeScoreCondition = (
  condition: Workflow.ScoreCondition,
): string => {
  const phrase = scoreConditionPhrase(condition);

  if (phrase === null) {
    return "Runs whatever the score.";
  }

  const always =
    condition.episode === null
      ? " Always runs for episodes and sports."
      : condition.movie === null
        ? " Always runs for movies."
        : "";

  return `Runs only ${phrase}.${always}`;
};

/**
 * Short badge text of a score condition.
 *
 * @param condition - Score condition.
 * @returns "Score up to 90%", or `null` without a condition.
 */
export const scoreConditionBadge = (
  condition: Workflow.ScoreCondition,
): string | null => {
  const values = [condition.episode, condition.movie].filter(
    (value): value is number => value !== null,
  );

  if (values.length === 0) {
    return null;
  }

  const shown = [...new Set(values)].map((value) => `${value}%`).join(" / ");

  return condition.operator === "lt"
    ? `Score below ${shown}`
    : `Score up to ${shown}`;
};

/**
 * Describe which languages an attempt is used for.
 *
 * @param languages - Language codes, `null` for all.
 * @param resolveLanguageName - Code to name lookup.
 * @returns "all languages", or the names joined with "or".
 */
export const describeLanguages = (
  languages: readonly string[] | null,
  resolveLanguageName: LanguageNameResolver,
): string =>
  languages === null
    ? "all languages"
    : languages.length === 0
      ? "the languages you choose"
      : joinWords(languages.map(resolveLanguageName), "or");

/**
 * Describe which kinds of search an attempt runs for.
 *
 * @param triggers - Triggers of the attempt.
 * @returns "any search", or the kinds joined with "and".
 */
export const describeTriggers = (
  triggers: readonly Workflow.Trigger[],
): string =>
  hasAllTriggers(triggers)
    ? "any search"
    : joinWords(
        orderedTriggers(triggers).map((trigger) => triggerPhrases[trigger]),
      );

/**
 * Tell which wanted languages and kinds of search no attempt covers: their
 * subtitles stay missing.
 *
 * @param attempts - Attempts of the workflow.
 * @param resolveLanguageName - Code to name lookup.
 * @param defaultSource - Global fallback source language, when known.
 * @returns One sentence per gap.
 */
export const coverageWarnings = (
  attempts: readonly DescribedAttempt[],
  resolveLanguageName: LanguageNameResolver,
  defaultSource?: string | null,
): string[] => {
  // An attempt never searches the language it translates from.
  const sourceOf = (attempt: DescribedAttempt) => {
    const translate = translateStepOf(attempt);
    return translate ? (translate.from ?? defaultSource ?? null) : null;
  };
  const isLimited = (attempt: DescribedAttempt) =>
    attempt.languages !== null && attempt.languages.length > 0;
  const covered = (covering: readonly DescribedAttempt[]) =>
    allTriggers.filter((trigger) =>
      covering.some((attempt) => attempt.triggers.includes(trigger)),
    );
  const phrases = (triggers: readonly Workflow.Trigger[]) =>
    joinWords(triggers.map((trigger) => triggerPhrases[trigger]));

  const anywhere = covered(attempts);
  const unlimited = attempts.filter((attempt) => !isLimited(attempt));
  const listed = [
    ...new Set(attempts.flatMap((attempt) => attempt.languages ?? [])),
  ];
  const names = describeLanguages(listed, resolveLanguageName);
  const sources = attempts
    .map(sourceOf)
    .filter((code): code is string => code !== null);
  // Without an attempt for every language, the others are already reported.
  const checked = [
    ...new Set([...listed, ...(unlimited.length > 0 ? sources : [])]),
  ];
  const warnings: string[] = [];

  const never = allTriggers.filter((trigger) => !anywhere.includes(trigger));
  // Without any kind of search, each attempt already says it never runs.
  if (never.length > 0 && anywhere.length > 0) {
    warnings.push(`Nothing is searched during ${phrases(never)}.`);
  }

  // A subtitle goes missing when the file arrives: a delayed attempt waits.
  const isDelayed = (covering: readonly DescribedAttempt[]) => {
    const onImport = covering.filter((attempt) =>
      attempt.triggers.includes("import"),
    );

    return (
      onImport.length > 0 &&
      onImport.every((attempt) => attempt.missingDays > 0)
    );
  };
  const waiting = listed.filter((code) =>
    isDelayed(
      attempts.filter(
        (attempt) => !isLimited(attempt) || attempt.languages?.includes(code),
      ),
    ),
  );
  const othersWait = isDelayed(unlimited);
  const reason = "every attempt that runs then waits for days first.";

  if (
    (unlimited.length === 0 || othersWait) &&
    waiting.length === listed.length &&
    isDelayed(attempts)
  ) {
    warnings.push(`New files get nothing at import: ${reason}`);
  } else {
    if (othersWait && listed.length > 0) {
      warnings.push(
        `Languages other than ${names} get nothing at import: ${reason}`,
      );
    }

    if (waiting.length > 0) {
      const verb = waiting.length === 1 ? "gets" : "get";

      warnings.push(
        `${joinWords(waiting.map(resolveLanguageName))} ${verb} nothing at import: ${reason}`,
      );
    }
  }

  if (unlimited.length === 0 && listed.length > 0) {
    warnings.push(`Languages other than ${names} are never searched.`);
  } else if (listed.length > 0) {
    const others = covered(unlimited);
    const gaps = anywhere.filter((trigger) => !others.includes(trigger));

    if (gaps.length > 0) {
      warnings.push(
        `Languages other than ${names} are not searched during ${phrases(gaps)}.`,
      );
    }
  }

  // Listed languages with the same gaps share a sentence.
  const byGaps = new Map<string, string[]>();

  for (const code of checked) {
    const own = covered(
      attempts.filter(
        (attempt) =>
          sourceOf(attempt) !== code &&
          (!isLimited(attempt) || attempt.languages?.includes(code)),
      ),
    );
    const gaps = anywhere.filter((trigger) => !own.includes(trigger));

    if (gaps.length > 0) {
      const key = phrases(gaps);
      byGaps.set(key, [...(byGaps.get(key) ?? []), code]);
    }
  }

  for (const [gaps, codes] of byGaps) {
    const verb = codes.length === 1 ? "is" : "are";
    const what =
      gaps === phrases(anywhere)
        ? "never searched"
        : `not searched during ${gaps}`;

    warnings.push(
      `${joinWords(codes.map(resolveLanguageName))} ${verb} ${what}.`,
    );
  }

  return warnings;
};

/**
 * Describe all conditions of an attempt as one sentence.
 *
 * @param attempt - Attempt to describe.
 * @param resolveLanguageName - Code to name lookup.
 * @returns The sentence.
 */
export const describeAttemptConditions = (
  attempt: Workflow.AttemptDefinition,
  resolveLanguageName: LanguageNameResolver,
): string => {
  const languages = describeLanguages(attempt.languages, resolveLanguageName);
  const when =
    attempt.triggers.length === 0
      ? "but no kind of search is selected"
      : `during ${describeTriggers(attempt.triggers)}`;
  const days =
    attempt.missingDays > 0
      ? `, once the subtitle has been missing for ${plural(attempt.missingDays, "day")}${
          attempt.triggers.includes("manual")
            ? " (manual searches do not wait)"
            : ""
        }`
      : "";

  return `Used for ${languages}, ${when}${days}.`;
};

/**
 * List the badges of the conditions of an attempt that differ from the default.
 *
 * @param attempt - Attempt to describe.
 * @param resolveLanguageName - Code to name lookup.
 * @returns Badge texts.
 */
export const attemptConditionBadges = (
  attempt: Workflow.AttemptDefinition,
  resolveLanguageName: LanguageNameResolver,
): string[] => {
  const badges: string[] = [];

  if (attempt.languages !== null && attempt.languages.length > 0) {
    badges.push(
      `Only ${joinWords(attempt.languages.map(resolveLanguageName), "or")}`,
    );
  }

  if (attempt.triggers.length > 0 && !hasAllTriggers(attempt.triggers)) {
    const labels = orderedTriggers(attempt.triggers).map(
      (trigger) => triggerShortLabels[trigger],
    );

    badges.push(
      labels.length === 1
        ? `${labels[0]} only`
        : joinWords([
            labels[0],
            ...labels.slice(1).map((l) => l.toLowerCase()),
          ]),
    );
  }

  if (attempt.missingDays > 0) {
    badges.push(`After ${plural(attempt.missingDays, "day")}`);
  }

  return badges;
};

const unavailable = (
  availability: Workflow.Availability,
  fallback: string,
): string => availability.reason ?? fallback;

/**
 * List why the source of an attempt cannot be used.
 *
 * @param attempt - Attempt of a custom workflow.
 * @param capabilities - Availability of sources and steps, when loaded.
 * @returns The warning, or `null` when the source can be used.
 */
export const sourceWarning = (
  attempt: Pick<Workflow.AttemptDefinition, "source">,
  capabilities: Workflow.Capabilities | undefined,
): string | null => {
  const availability = capabilities?.sources[attempt.source];

  if (availability === undefined || availability.available) {
    return null;
  }

  return `${unavailable(availability, "This source is not available.")} ${skippedAttempt}`;
};

/**
 * Tell why a step of a custom workflow cannot run.
 *
 * A translation that cannot run skips its whole attempt. A step without its
 * own source language also needs the global one. A modifications step with
 * its own modifications is always available.
 *
 * @param step - Transform or final step.
 * @param capabilities - Availability of sources and steps, when loaded.
 * @returns The warning, or `null` when the step can run.
 */
export const stepWarning = (
  step: Workflow.Transform,
  capabilities: Workflow.Capabilities | undefined,
): string | null => {
  if (capabilities === undefined) {
    return null;
  }

  if (step.type === "translate") {
    const translate = capabilities.transforms.translate;

    if (step.from === null && !translate.defaultSource) {
      return `${noSourceLanguage} ${skippedAttempt}`;
    }

    return translate.available
      ? null
      : `${unavailable(translate, "The translator is not available.")} ${skippedAttempt}`;
  }

  // A step with its own content does not depend on the settings.
  if (
    (step.type === "mods" && step.mods !== null) ||
    (step.type === "command" && step.command !== null)
  ) {
    return null;
  }

  const availability = capabilities.transforms[step.type];

  return availability.available
    ? null
    : `${unavailable(availability, "This step is not available.")} ${skippedStep}`;
};

/**
 * Collect the warnings of an attempt and its steps.
 *
 * @param attempt - Attempt of a custom workflow.
 * @param capabilities - Availability of sources and steps, when loaded.
 * @returns The warnings, source first.
 */
export const attemptWarnings = (
  attempt: Workflow.AttemptDefinition,
  capabilities: Workflow.Capabilities | undefined,
): string[] =>
  [
    sourceWarning(attempt, capabilities),
    ...attempt.transforms.map((step) => stepWarning(step, capabilities)),
  ].filter((warning): warning is string => warning !== null);

// "an English subtitle", or "a subtitle in the default source language".
const languageNoun = (language: string, noun: string): string => {
  if (language.startsWith("the ")) {
    return `a ${noun} in ${language}`;
  }

  return `${/^[aeiou]/i.test(language) ? "an" : "a"} ${language} ${noun}`;
};

const sourcePhrase = (
  attempt: Workflow.AttemptDefinition,
  translation: string | null,
): string => {
  switch (attempt.source) {
    case "providers":
      return translation === null
        ? "search your providers"
        : `search your providers for ${languageNoun(translation, "subtitle")}`;
    case "embedded":
      return translation === null
        ? "extract a matching track from the video file"
        : `extract ${languageNoun(translation, "track")} from the video file`;
    case "whisper":
      return translation === null
        ? "generate it from the audio with Whisper"
        : `generate ${languageNoun(translation, "subtitle")} with Whisper`;
    case "existing":
      if (translation === null || translation.startsWith("the ")) {
        return `take your existing subtitle in ${translation ?? "another language"}`;
      }

      return `take your existing ${translation} subtitle`;
  }
};

const stepPhrase = (step: Workflow.Transform): string => {
  const base = {
    translate: "translate it",
    sync: "synchronize it",
    mods: "apply the modifications",
    command: "run your command",
  }[step.type];
  const condition = scoreConditionPhrase(step.maxScore);

  return condition === null ? base : `${base} ${condition}`;
};

export interface SummaryOptions {
  resolveLanguageName: LanguageNameResolver;
  // Global fallback source language of the translations, when known.
  defaultSource?: string | null;
  // Availability of sources and steps. Absent: no warning.
  capabilities?: Workflow.Capabilities;
}

export interface AttemptSummary {
  label: string;
  text: string;
  warnings: string[];
}

export interface WorkflowSummary {
  attempts: AttemptSummary[];
  // Wanted languages and searches that no attempt covers.
  coverageWarnings: string[];
  // What happens once found.
  finalSteps: string;
  finalWarnings: string[];
  always: string;
  fallthrough: string;
}

/**
 * Describe the hidden rule of a default workflow attempt which waits for
 * another one.
 *
 * @param attempt - Attempt of the default workflow.
 * @param workflow - Its workflow.
 * @param options - Language lookup and default source.
 * @returns The sentence, or `null` without such a rule.
 */
export const onlyIfNoSourceRule = (
  attempt: DescribedAttempt,
  workflow: DescribedWorkflow,
  options: SummaryOptions,
): string | null => {
  const referenceId = attempt.onlyIfNoSourceFrom;

  if (referenceId === null || referenceId === undefined) {
    return null;
  }

  const index = workflow.attempts.findIndex(
    (value) => value.id === referenceId,
  );
  const reference = workflow.attempts[index];

  if (reference === undefined) {
    return null;
  }

  const translate = translateStepOf(reference);
  const language = translate
    ? translationSourceName(
        translate,
        options.resolveLanguageName,
        options.defaultSource,
      )
    : null;
  const what =
    language === null || language.startsWith("the ")
      ? "source subtitle"
      : `${language} subtitle`;

  return reference.source === "providers"
    ? `Only if no ${what} was found online.`
    : `Only if attempt ${index + 1} found no ${what}.`;
};

/**
 * Describe the Whisper last resort of a default workflow providers attempt.
 * It reflects the scheduled searches: the series searches and imports have
 * their own settings.
 *
 * @param attempt - Attempt of the default workflow.
 * @returns The sentence, or `null` when it does not apply.
 */
export const whisperLastResortRule = (
  attempt: DescribedAttempt,
): string | null => {
  if (
    attempt.source !== "providers" ||
    attempt.whisperLastResort === undefined
  ) {
    return null;
  }

  return attempt.whisperLastResort
    ? "During scheduled searches, if no provider reaches the minimum score, a Whisper subtitle is used as a last resort. Single series searches and imports follow their own Whisper settings."
    : "Whisper is not used as a last resort during scheduled searches.";
};

/**
 * Summarise a whole workflow for the "What this means" panel.
 *
 * @param workflow - Definition, or the default workflow as the API sends it.
 * @param options - Language lookup, default source and capabilities.
 * @returns The summary.
 */
export const summarizeWorkflow = (
  workflow: DescribedWorkflow,
  options: SummaryOptions,
): WorkflowSummary => {
  const { capabilities, defaultSource, resolveLanguageName } = options;

  const attempts = workflow.attempts.map((attempt, index) => {
    const translate = translateStepOf(attempt);
    const translation = translate
      ? translationSourceName(translate, resolveLanguageName, defaultSource)
      : null;

    const conditions: string[] = [];

    if (attempt.triggers.length > 0 && !hasAllTriggers(attempt.triggers)) {
      conditions.push(`during ${describeTriggers(attempt.triggers)}`);
    }

    if (attempt.languages !== null && attempt.languages.length > 0) {
      conditions.push(
        `for ${describeLanguages(attempt.languages, resolveLanguageName)}`,
      );
    }

    if (attempt.missingDays > 0) {
      const atOnce = attempt.triggers.includes("manual")
        ? ", or at once for a manual search"
        : "";

      conditions.push(`after ${plural(attempt.missingDays, "day")}${atOnce}`);
    }

    const actions = [
      sourcePhrase(attempt, translation),
      ...attempt.transforms.map(stepPhrase),
    ];
    const action = joinWords(actions);
    const conditional =
      conditions.length > 0 ? `${conditions.join(", ")}: ${action}` : action;
    const sentence =
      index > 0 ? `If that fails, ${conditional}` : capitalize(conditional);

    const rules = [
      onlyIfNoSourceRule(attempt, workflow, options),
      whisperLastResortRule(attempt),
      translate && ["providers", "whisper"].includes(attempt.source)
        ? existingSourceRule
        : null,
      attempt.triggers.length === 0
        ? "It never runs: no kind of search is selected."
        : null,
    ].filter((rule): rule is string => rule !== null);
    const text = [`${sentence}.`, ...rules].join(" ");

    return {
      label: `Attempt ${index + 1}`,
      text,
      warnings: attemptWarnings(attempt, capabilities),
    };
  });

  const finalSteps =
    workflow.finalSteps.length === 0
      ? "Once found, the subtitle is kept as it is."
      : `Once found: ${joinWords(workflow.finalSteps.map(stepPhrase), "and then")}.`;

  return {
    attempts,
    finalSteps,
    coverageWarnings: coverageWarnings(
      workflow.attempts,
      resolveLanguageName,
      defaultSource,
    ),
    finalWarnings: workflow.finalSteps
      .map((step) => stepWarning(step, capabilities))
      .filter((warning): warning is string => warning !== null),
    always:
      "Always, once: save the subtitle, add it to the history, send notifications and refresh Sonarr or Radarr and your media servers.",
    fallthrough: "If every attempt fails, Bazarr tries again later.",
  };
};

/**
 * Describe how many media use a workflow.
 *
 * @param usage - Counts of the API.
 * @returns "2 series and 1 movie", or `null` when nothing uses it.
 */
export const describeUsage = (usage: Workflow.Usage): string | null => {
  const parts = [
    usage.series > 0 ? `${usage.series} series` : null,
    usage.movie > 0 ? plural(usage.movie, "movie") : null,
    usage.sports > 0 ? plural(usage.sports, "league") : null,
  ].filter((part): part is string => part !== null);

  return parts.length > 0 ? joinWords(parts) : null;
};

const processingSettings = "/settings/subtitles/processing";

/**
 * Settings that control the source of a default workflow attempt.
 *
 * @param attempt - Attempt of the default workflow.
 * @param mediaType - Media type of the visible default workflow.
 * @returns The links, most relevant first.
 */
export const sourceSettingLinks = (
  attempt: DescribedAttempt,
  mediaType: Workflow.MediaType,
): SettingLink[] => {
  const minimumScore: SettingLink = {
    label: "Minimum score",
    to:
      mediaType === "sports"
        ? "/settings/library/sportarr"
        : "/settings/subtitles/search",
  };

  switch (attempt.source) {
    case "providers": {
      const links: SettingLink[] = [
        { label: "Providers", to: "/settings/providers/subtitles" },
        minimumScore,
      ];

      if (attempt.whisperLastResort !== undefined) {
        links.push({ label: "Whisper as fallback", to: processingSettings });
      }

      return links;
    }
    case "embedded":
      return translateStepOf(attempt)
        ? [{ label: "Embedded subtitles", to: "/settings/subtitles/files" }]
        : [
            {
              label: "Embedded subtitles provider",
              to: "/settings/providers/subtitles",
            },
          ];
    case "whisper":
      return [
        { label: "Whisper provider", to: "/settings/providers/subtitles" },
      ];
    case "existing":
      return [];
  }
};

/**
 * Settings that control a step of the default workflow.
 *
 * @param step - Transform or final step.
 * @returns The links.
 */
export const stepSettingLinks = (step: Workflow.Transform): SettingLink[] => {
  switch (step.type) {
    case "translate":
      return [{ label: "Translation", to: "/settings/providers/translation" }];
    case "sync":
      return [{ label: "Audio synchronization", to: processingSettings }];
    case "mods":
      return [{ label: "Subtitle modifications", to: processingSettings }];
    case "command":
      return [{ label: "Custom post-processing", to: processingSettings }];
  }
};

/**
 * Describe what happens to the source file of a translation.
 *
 * @param step - Translate step.
 * @param source - Source of its attempt.
 * @param languageName - Name of the language translated from.
 * @returns The sentence.
 */
export const describeKeepSource = (
  step: Workflow.TranslateStep,
  source: Workflow.SourceType,
  languageName: string,
): string => {
  if (source === "existing") {
    return "The existing subtitle is always kept.";
  }

  const file = source === "embedded" ? "extracted track" : "source subtitle";

  return step.keepSource
    ? `The ${file} is kept and recorded like any other subtitle.`
    : `The ${file} in ${languageName} is removed once translated. A file you already had is never removed.`;
};

export interface DisabledDefaultStep {
  text: string;
  link: SettingLink;
}

/**
 * List the steps the settings leave out of the default workflow.
 *
 * @param workflow - Default workflow of one media type.
 * @returns What is turned off, with the setting to change.
 */
export const disabledDefaultSteps = (
  workflow: DescribedWorkflow,
): DisabledDefaultStep[] => {
  const types = new Set(workflow.finalSteps.map((step) => step.type));
  const result: DisabledDefaultStep[] = [];

  if (!workflow.attempts.some((attempt) => translateStepOf(attempt))) {
    result.push({
      text: "Translating a subtitle from another language is turned off.",
      link: { label: "Translation", to: "/settings/providers/translation" },
    });
  }

  if (!types.has("mods")) {
    result.push({
      text: "No subtitle modification is selected.",
      link: { label: "Subtitle modifications", to: processingSettings },
    });
  }

  if (!types.has("sync")) {
    result.push({
      text: "Audio synchronization is turned off.",
      link: { label: "Audio synchronization", to: processingSettings },
    });
  }

  if (!types.has("command")) {
    result.push({
      text: "Custom post-processing is turned off.",
      link: { label: "Custom post-processing", to: processingSettings },
    });
  }

  return result;
};

/**
 * Rules of the default workflow that its definition does not show.
 *
 * @param attempt - Attempt of the default workflow.
 * @param index - Its position.
 * @param workflow - The default workflow.
 * @param options - Language lookup and default source.
 * @returns The sentences.
 */
export const defaultAttemptRules = (
  attempt: DescribedAttempt,
  index: number,
  workflow: DescribedWorkflow,
  options: SummaryOptions,
): string[] => {
  const rules: string[] = [];
  const translate = translateStepOf(attempt);

  if (attempt.source === "embedded" && !translate && index === 0) {
    rules.push(
      "Runs first because embedded subtitles are preferred in the embedded subtitles provider settings.",
    );
  }

  const whisper = whisperLastResortRule(attempt);

  if (whisper !== null) {
    rules.push(whisper);
  }

  const onlyIf = onlyIfNoSourceRule(attempt, workflow, options);

  if (onlyIf !== null) {
    rules.push(onlyIf);
  }

  if (translate && attempt.source === "providers") {
    rules.push(existingSourceRule);
  }

  if (translate) {
    rules.push(
      "Skipped when the wanted language is the source language.",
      "Upgrades never translate.",
    );
  }

  return rules;
};
