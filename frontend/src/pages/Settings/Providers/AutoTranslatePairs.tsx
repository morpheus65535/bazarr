import { FunctionComponent, useCallback, useMemo, useState } from "react";
import {
  ActionIcon,
  Badge,
  Button,
  Card,
  Group,
  Select,
  Stack,
  Text,
} from "@mantine/core";
import {
  faArrowRight,
  faPlus,
  faTrash,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useLanguages } from "@/apis/hooks";
import { useFormActions } from "@/pages/Settings/utilities/FormValues";
import { useSettingValue } from "@/pages/Settings/utilities/hooks";

const autoTranslatePairsKey = "settings-translator-auto_translate_pairs";

const AutoTranslatePairs: FunctionComponent = () => {
  const { data: languages } = useLanguages();
  const configuredPairs = useSettingValue<string[]>(autoTranslatePairsKey, {
    defaultValue: [],
  });
  const pairs = useMemo(() => configuredPairs ?? [], [configuredPairs]);
  const { setValue } = useFormActions();

  const [sourceLang, setSourceLang] = useState<string | null>(null);
  const [targetLang, setTargetLang] = useState<string | null>(null);

  const languageMap = useMemo(() => {
    const map = new Map<string, string>();
    (languages ?? []).forEach((lang) => {
      map.set(lang.code2.toLowerCase(), lang.name);
    });
    return map;
  }, [languages]);

  const selectOptions = useMemo(() => {
    return [...(languages ?? [])]
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((lang) => ({
        value: lang.code2.toLowerCase(),
        label: `${lang.name} (${lang.code2})`,
      }));
  }, [languages]);

  const sourceSelectOptions = useMemo(
    () => [
      { value: "auto", label: "Auto-detect (any language)" },
      ...selectOptions,
    ],
    [selectOptions],
  );

  const normalizedSource = sourceLang?.trim().toLowerCase() ?? "";
  const normalizedTarget = targetLang?.trim().toLowerCase() ?? "";
  const candidatePair =
    normalizedSource && normalizedTarget
      ? `${normalizedSource}:${normalizedTarget}`
      : "";

  const canAdd =
    Boolean(normalizedSource) &&
    Boolean(normalizedTarget) &&
    normalizedSource !== normalizedTarget &&
    !pairs.includes(candidatePair);

  const handleAdd = useCallback(() => {
    if (!canAdd) {
      return;
    }
    setValue([...pairs, candidatePair], autoTranslatePairsKey);
    setSourceLang(null);
    setTargetLang(null);
  }, [canAdd, candidatePair, pairs, setValue]);

  const handleRemove = useCallback(
    (pairToRemove: string) => {
      setValue(
        pairs.filter((pair) => pair !== pairToRemove),
        autoTranslatePairsKey,
      );
    },
    [pairs, setValue],
  );

  return (
    <Stack gap="xs">
      <Text size="sm" fw={500}>
        Language Pairs
      </Text>
      <Group align="flex-end" wrap="wrap">
        <Select
          label="Source Language"
          placeholder="Select source language"
          searchable
          clearable
          data={sourceSelectOptions}
          value={sourceLang}
          onChange={setSourceLang}
          style={{ flex: 1, minWidth: 180 }}
        />
        <Select
          label="Target Language"
          placeholder="Select target language"
          searchable
          clearable
          data={selectOptions}
          value={targetLang}
          onChange={setTargetLang}
          style={{ flex: 1, minWidth: 180 }}
        />
        <Button
          leftSection={<FontAwesomeIcon icon={faPlus} />}
          disabled={!canAdd}
          onClick={handleAdd}
        >
          Add Pair
        </Button>
      </Group>

      {pairs.length === 0 ? (
        <Text size="xs" c="dimmed">
          No language pairs configured. Add at least one source to target pair
          to enable automatic translation.
        </Text>
      ) : (
        <Stack gap="xs">
          {pairs.map((pair) => {
            const [src = "", dst = ""] = pair.split(":");
            const srcLabel =
              src.toLowerCase() === "auto"
                ? "Auto-detect"
                : (languageMap.get(src.toLowerCase()) ?? src);
            const dstLabel = languageMap.get(dst.toLowerCase()) ?? dst;
            return (
              <Card key={pair} withBorder padding="xs">
                <Group justify="space-between" wrap="nowrap">
                  <Group gap="xs">
                    <Badge variant="light">
                      {srcLabel} ({src})
                    </Badge>
                    <FontAwesomeIcon icon={faArrowRight} aria-hidden />
                    <Badge variant="light" color="green">
                      {dstLabel} ({dst})
                    </Badge>
                  </Group>
                  <ActionIcon
                    color="red"
                    variant="subtle"
                    aria-label={`Remove pair ${pair}`}
                    onClick={() => handleRemove(pair)}
                  >
                    <FontAwesomeIcon icon={faTrash} />
                  </ActionIcon>
                </Group>
              </Card>
            );
          })}
        </Stack>
      )}
    </Stack>
  );
};

export default AutoTranslatePairs;
