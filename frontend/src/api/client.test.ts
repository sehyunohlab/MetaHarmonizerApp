import { describe, expect, it, vi } from 'vitest';
import { apiFetch } from './http';
import { uploadAndHarmonize } from './client';

vi.mock('./http', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./http')>()),
  apiFetch: vi.fn(),
}));

describe('uploadAndHarmonize', () => {
  it('sends ontology columns as a JSON array so names keep their commas', async () => {
    vi.mocked(apiFetch).mockResolvedValue({});

    await uploadAndHarmonize(new File(['a'], 'study.csv'), {
      ontologyColumns: ['Diagnosis, primary', 'Age'],
    });

    const form = vi.mocked(apiFetch).mock.calls[0][1]?.body as FormData;
    expect(JSON.parse(String(form.get('ontology_columns')))).toEqual(['Diagnosis, primary', 'Age']);
  });
});
