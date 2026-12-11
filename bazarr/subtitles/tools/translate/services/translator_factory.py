# coding=utf-8

class TranslatorFactory:
    SUPPORTED_TRANSLATORS = ('google_translate', 'gemini', 'lingarr', 'openai_compatible', 'libretranslate')
    _LEGACY_ALIASES = {
        'google': 'google_translate',
        'openai': 'openai_compatible',
        'deepseek': 'openai_compatible',
        'opencode': 'openai_compatible',
        'libre_translate': 'libretranslate',
    }

    @classmethod
    def normalize_translator_type(cls, translator_type):
        if not isinstance(translator_type, str):
            return None
        normalized = translator_type.strip().lower()
        if not normalized:
            return None
        return cls._LEGACY_ALIASES.get(normalized, normalized)

    @classmethod
    def create_translator(cls, translator_type, **kwargs):
        normalized = cls.normalize_translator_type(translator_type) or translator_type
        if normalized == 'google_translate':
            from .google_translator import GoogleTranslatorService
            return GoogleTranslatorService(**kwargs)

        elif normalized == 'gemini':
            from .gemini_translator import GeminiTranslatorService
            return GeminiTranslatorService(**kwargs)

        elif normalized == 'lingarr':
            from .lingarr_translator import LingarrTranslatorService
            return LingarrTranslatorService(**kwargs)

        elif normalized == 'openai_compatible':
            from .openai_compatible_translator import OpenAICompatibleTranslatorService
            return OpenAICompatibleTranslatorService(**kwargs)

        elif normalized == 'libretranslate':
            from .libretranslate_translator import LibreTranslateTranslatorService
            return LibreTranslateTranslatorService(**kwargs)

        else:
            raise ValueError(
                f"Unknown translator type: '{translator_type}'"
            )
