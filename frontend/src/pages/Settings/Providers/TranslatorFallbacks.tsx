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
  faArrowDown,
  faArrowUp,
  faPlus,
  faTrash,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useFormActions } from "@/pages/Settings/utilities/FormValues";
import { useSettingValue } from "@/pages/Settings/utilities/hooks";
import { normalizeTranslatorKey, translatorOption } from "./options";

const translatorTypeKey = "settings-translator-translator_type";
const fallbackTranslatorsKey = "settings-translator-fallback_translators";

const TranslatorFallbacks: FunctionComponent = () => {
  const configuredPrimary = useSettingValue<string>(translatorTypeKey, {
    defaultValue: "google_translate",
  });
  const configuredFallbacks = useSettingValue<string[]>(
    fallbackTranslatorsKey,
    {
      defaultValue: [],
    },
  );
  const { setValue } = useFormActions();
  const [selectedFallback, setSelectedFallback] = useState<string | null>(null);

  const primary =
    normalizeTranslatorKey(configuredPrimary) || "google_translate";

  const labelMap = useMemo(() => {
    const map = new Map<string, string>();
    translatorOption.forEach((option) => {
      map.set(option.value, option.label);
    });
    return map;
  }, []);

  const fallbacks = useMemo(() => {
    const result: string[] = [];
    (configuredFallbacks ?? []).forEach((item) => {
      const normalized = normalizeTranslatorKey(item);
      if (
        normalized &&
        normalized !== primary &&
        !result.includes(normalized)
      ) {
        result.push(normalized);
      }
    });
    return result;
  }, [configuredFallbacks, primary]);

  const availableOptions = useMemo(() => {
    return translatorOption
      .filter((opt) => opt.value !== primary && !fallbacks.includes(opt.value))
      .map((opt) => ({
        value: opt.value,
        label: opt.label,
      }));
  }, [primary, fallbacks]);

  const candidate = normalizeTranslatorKey(selectedFallback);
  const canAdd =
    Boolean(candidate) &&
    candidate !== primary &&
    !fallbacks.includes(candidate);

  const handleAdd = useCallback(() => {
    if (!canAdd) {
      return;
    }
    setValue([...fallbacks, candidate], fallbackTranslatorsKey);
    setSelectedFallback(null);
  }, [canAdd, candidate, fallbacks, setValue]);

  const handleMove = useCallback(
    (index: number, delta: -1 | 1) => {
      const targetIndex = index + delta;
      if (targetIndex < 0 || targetIndex >= fallbacks.length) {
        return;
      }
      const next = [...fallbacks];
      const [moved] = next.splice(index, 1);
      next.splice(targetIndex, 0, moved);
      setValue(next, fallbackTranslatorsKey);
    },
    [fallbacks, setValue],
  );

  const handleRemove = useCallback(
    (provider: string) => {
      setValue(
        fallbacks.filter((item) => item !== provider),
        fallbackTranslatorsKey,
      );
    },
    [fallbacks, setValue],
  );

  return (
    <Stack gap="xs" mt="xs">
      <Text size="sm" fw={500}>
        Fallback Translators (Priority Order)
      </Text>
      <Group align="flex-end" wrap="wrap">
        <Select
          label="Fallback Translator"
          placeholder="Select fallback translator"
          clearable
          data={availableOptions}
          value={selectedFallback}
          onChange={setSelectedFallback}
          style={{ flex: 1, minWidth: 220 }}
        />
        <Button
          leftSection={<FontAwesomeIcon icon={faPlus} />}
          disabled={!canAdd}
          onClick={handleAdd}
        >
          Add Fallback
        </Button>
      </Group>

      {fallbacks.length === 0 ? (
        <Text size="xs" c="dimmed">
          No fallback translators configured. If the primary translator fails or
          does not support a language pair, configured fallbacks will be tried
          in order.
        </Text>
      ) : (
        <Stack gap="xs">
          {fallbacks.map((provider, index) => {
            const label = labelMap.get(provider) ?? provider;
            return (
              <Card key={provider} withBorder padding="xs">
                <Group justify="space-between" wrap="nowrap">
                  <Group gap="xs">
                    <Badge variant="light">#{index + 1}</Badge>
                    <Text size="sm">{label}</Text>
                  </Group>
                  <Group gap="xs">
                    <ActionIcon
                      variant="subtle"
                      aria-label={`Move ${label} up`}
                      disabled={index === 0}
                      onClick={() => handleMove(index, -1)}
                    >
                      <FontAwesomeIcon icon={faArrowUp} />
                    </ActionIcon>
                    <ActionIcon
                      variant="subtle"
                      aria-label={`Move ${label} down`}
                      disabled={index === fallbacks.length - 1}
                      onClick={() => handleMove(index, 1)}
                    >
                      <FontAwesomeIcon icon={faArrowDown} />
                    </ActionIcon>
                    <ActionIcon
                      color="red"
                      variant="subtle"
                      aria-label={`Remove fallback ${label}`}
                      onClick={() => handleRemove(provider)}
                    >
                      <FontAwesomeIcon icon={faTrash} />
                    </ActionIcon>
                  </Group>
                </Group>
              </Card>
            );
          })}
        </Stack>
      )}
    </Stack>
  );
};

export default TranslatorFallbacks;
