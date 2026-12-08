import { describe, expect, it } from 'vitest';
import {
  buildCharacterFeedbackPayloads,
  normalizeNameKey,
  uniqueClassificationSuggestions,
} from './classification-feedback.utils';

describe('classification-feedback.utils', () => {
  it('normalizes name keys by trimming and lowercasing', () => {
    expect(normalizeNameKey('  Saber Alter  ')).toBe('saber alter');
    expect(normalizeNameKey('RIN TOHSAKA')).toBe('rin tohsaka');
  });

  it('deduplicates suggestions by normalized name keeping highest confidence', () => {
    const result = uniqueClassificationSuggestions([
      { name: 'Saber Alter', confidence: 0.72, source: 'a' },
      { name: '  saber alter ', confidence: 0.91, source: 'b' },
      { name: 'Rin Tohsaka', confidence: 0.85, source: 'c' },
    ]);

    expect(result).toHaveLength(2);
    expect(result[0]).toEqual({ name: '  saber alter ', confidence: 0.91, source: 'b' });
    expect(result[1]).toEqual({ name: 'Rin Tohsaka', confidence: 0.85, source: 'c' });
  });

  it('returns empty payloads when no non-empty character names are provided', () => {
    expect(
      buildCharacterFeedbackPayloads('m1', ['   ', ''], [{ name: 'Saber', confidence: 0.9 }]),
    ).toEqual([]);
  });

  it('marks matched suggestions accepted, unmatched suggestions rejected, and manual additions accepted', () => {
    const payloads = buildCharacterFeedbackPayloads(
      'm1',
      [' saber alter ', 'Rin Tohsaka'],
      [
        {
          name: 'Saber Alter',
          confidence: 0.88,
          entity_id: 'e1',
          series_name: 'Fate/stay night',
          source: 'prototype',
          model_version: 'clip_v1',
          visual_similarity: 0.84,
          explanation: 'Visual match',
        },
        {
          name: 'Archer',
          confidence: 0.75,
          source: 'prototype',
        },
      ],
    );

    expect(payloads).toEqual([
      {
        media_id: 'm1',
        entity_type: 'character',
        suggested_entity_id: 'e1',
        suggested_name: 'Saber Alter',
        series_name: 'Fate/stay night',
        action: 'accepted',
        source: 'prototype',
        model_version: 'clip_v1',
        similarity: 0.84,
        explanation: 'Visual match',
      },
      {
        media_id: 'm1',
        entity_type: 'character',
        suggested_entity_id: null,
        suggested_name: 'Archer',
        series_name: null,
        action: 'rejected',
        source: 'prototype',
        model_version: null,
        similarity: 0.75,
        explanation: null,
      },
      {
        media_id: 'm1',
        entity_type: 'character',
        suggested_name: 'Rin Tohsaka',
        action: 'accepted',
        source: 'manual_correction',
        similarity: null,
        explanation: null,
      },
    ]);
  });
});
