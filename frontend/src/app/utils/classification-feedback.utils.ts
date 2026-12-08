import {
  ImportBatchRecommendationSuggestionRead,
  LibraryClassificationFeedbackCreate,
} from '../models/processing';

/** Normalize a character/series name into a case-insensitive deduplication key. */
export function normalizeNameKey(value: string): string {
  return value.trim().toLocaleLowerCase();
}

/** Deduplicate classification suggestions by normalized name, keeping highest confidence. */
export function uniqueClassificationSuggestions(
  suggestions: ImportBatchRecommendationSuggestionRead[],
): ImportBatchRecommendationSuggestionRead[] {
  const byKey = new Map<string, ImportBatchRecommendationSuggestionRead>();
  for (const suggestion of suggestions) {
    const key = normalizeNameKey(suggestion.name);
    const current = byKey.get(key);
    if (!current || suggestion.confidence > current.confidence) {
      byKey.set(key, suggestion);
    }
  }
  return Array.from(byKey.values());
}

/** Build bulk character classification feedback items comparing final saved names against suggestions. */
export function buildCharacterFeedbackPayloads(
  mediaId: string,
  characterNames: string[],
  rawSuggestions: ImportBatchRecommendationSuggestionRead[],
): LibraryClassificationFeedbackCreate[] {
  const finalNames = characterNames.map((name) => name.trim()).filter((name) => !!name);
  if (finalNames.length === 0) {
    return [];
  }

  const finalNameKeys = new Set(finalNames.map((name) => normalizeNameKey(name)));
  const suggestions = uniqueClassificationSuggestions(rawSuggestions);
  const suggestedKeys = new Set(suggestions.map((suggestion) => normalizeNameKey(suggestion.name)));
  const payloads: LibraryClassificationFeedbackCreate[] = [];

  for (const suggestion of suggestions) {
    payloads.push({
      media_id: mediaId,
      entity_type: 'character',
      suggested_entity_id: suggestion.entity_id ?? null,
      suggested_name: suggestion.name,
      series_name: suggestion.series_name ?? null,
      action: finalNameKeys.has(normalizeNameKey(suggestion.name)) ? 'accepted' : 'rejected',
      source: suggestion.source ?? null,
      model_version: suggestion.model_version ?? null,
      similarity: suggestion.visual_similarity ?? suggestion.confidence,
      explanation: suggestion.explanation ?? null,
    });
  }

  for (const name of finalNames) {
    if (suggestedKeys.has(normalizeNameKey(name))) {
      continue;
    }
    payloads.push({
      media_id: mediaId,
      entity_type: 'character',
      suggested_name: name,
      action: 'accepted',
      source: 'manual_correction',
      similarity: null,
      explanation: null,
    });
  }

  return payloads;
}
