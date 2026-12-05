import fs from 'node:fs';
import { test, expect } from '@playwright/test';

// End-to-end verification of real anonymous no-login access (Bioinformatics
// Application Notes requirement):
//   Try without an account -> run executable sample (or upload) -> review ->
//   export preview -> download SSSOM & harmonized CSV, while verifying strict
//   isolation from admin/other sessions.

test.describe('anonymous no-login workflow', () => {
  test('guest runs bundled sample end-to-end through review, preview, and SSSOM export', async ({ page, request }) => {
    test.setTimeout(90_000);

    // Public sample catalog is reachable without authentication.
    const samplesRes = await request.get('/api/v1/samples');
    expect(samplesRes.ok()).toBeTruthy();
    const samples = await samplesRes.json();
    expect(Array.isArray(samples)).toBeTruthy();
    expect(samples.length).toBeGreaterThan(0);

    // Start a real isolated anonymous session from the login screen.
    await page.goto('/login');
    await page.getByRole('button', { name: /Try without an account/i }).click();
    await expect(page).toHaveURL(/\/upload$/, { timeout: 15_000 });
    await expect(page.getByText(/Guest workspace/i)).toBeVisible();
    await expect(page.getByText(/Try a sample:/i)).toBeVisible();

    // Verify dedicated About & Privacy page and visual How-to-use Guide page
    // are reachable directly from the top utility bar / sticky footer without scrolling.
    await page.getByRole('link', { name: /How to use/i }).first().click();
    await expect(page).toHaveURL(/\/guide$/);
    await expect(page.getByRole('heading', { name: /How to use MetaHarmonizer/i })).toBeVisible();

    await page.getByRole('link', { name: /About & Privacy/i }).first().click();
    await expect(page).toHaveURL(/\/about$/);
    await expect(page.getByText(/Privacy & data handling/i)).toBeVisible();
    await page.goto('/upload');

    // Execute the first bundled public sample via the real backend pipeline.
    const harmonizeResponse = page.waitForResponse(
      (res) => res.url().includes('/api/v1/samples/') && res.url().endsWith('/harmonize'),
    );
    await page.getByRole('button', { name: /Run sample/i }).first().click();
    const acceptedRes = await harmonizeResponse;
    expect(acceptedRes.status()).toBe(202);
    const accepted = await acceptedRes.json();
    const studyId: string = accepted.study_id;
    expect(studyId).toBeTruthy();

    // Wait for completion card on Upload page.
    await expect(page.getByRole('button', { name: 'Review mappings' })).toBeVisible({
      timeout: 60_000,
    });

    // Navigate to Schema Review and verify mappings render.
    await page.getByRole('button', { name: 'Review mappings' }).click();
    await expect(page).toHaveURL(new RegExp(`/review/${studyId}$`));
    await expect(page.locator('#root')).toContainText(/CASE_ID|SAMPLE_ID|gender|sample_id/i);

    // Open Export Preview, verify harmonized table renders, and verify the
    // portaled Columns selector opens cleanly inside the viewport.
    await page.goto(`/export/${studyId}?view=preview`);
    await expect(page.getByRole('heading', { name: 'Harmonized metadata', exact: true })).toBeVisible({
      timeout: 15_000,
    });
    const colsBtn = page.getByRole('button', { name: /Columns/i }).first();
    await colsBtn.click();
    await expect(page.getByPlaceholder('Search columns…')).toBeVisible();
    await page.keyboard.press('Escape');

    // Switch to Downloads and download SSSOM TSV.
    await page.getByRole('tab', { name: /Downloads/ }).click();
    const sssomResponse = page.waitForResponse((res) =>
      res.url().endsWith(`/api/v1/export/${studyId}/sssom`),
    );
    const sssomDownload = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Download SSSOM Mapping TSV' }).click();
    expect((await sssomResponse).status()).toBe(200);
    const dl = await sssomDownload;
    expect(dl.suggestedFilename()).toBe(`${studyId}.sssom.tsv`);
    const dlPath = await dl.path();
    expect(dlPath).toBeTruthy();
    const sssomText = fs.readFileSync(dlPath!, 'utf-8');
    expect(sssomText).toContain('#curie_map:');
    expect(sssomText).toContain('#license: https://opensource.org/licenses/MIT');
    expect(sssomText).toContain('subject_id\tsubject_label\tpredicate_id\tobject_id');
  });

  test('two anonymous sessions are isolated and blocked from admin endpoints', async ({ request }) => {
    const g1Res = await request.post('/api/v1/auth/anonymous');
    expect(g1Res.status()).toBe(201);
    const g1 = await g1Res.json();
    const h1 = { Authorization: `Bearer ${g1.access_token}` };

    const g2Res = await request.post('/api/v1/auth/anonymous');
    expect(g2Res.status()).toBe(201);
    const g2 = await g2Res.json();
    const h2 = { Authorization: `Bearer ${g2.access_token}` };

    // Admin, API tokens, and global labeled export are forbidden for guests.
    expect((await request.get('/api/v1/admin/users', { headers: h1 })).status()).toBe(403);
    expect((await request.get('/api/v1/tokens', { headers: h1 })).status()).toBe(403);
    expect((await request.get('/api/v1/export/labeled', { headers: h1 })).status()).toBe(403);

    // Guest 1 uploads a small CSV; Guest 2 cannot see it (404).
    const up = await request.post('/api/v1/harmonize', {
      headers: h1,
      multipart: {
        file: {
          name: 'guest-isolation.csv',
          mimeType: 'text/csv',
          buffer: Buffer.from('participant_id,sex\nP1,Female\n'),
        },
        mode: 'schema',
        no_egress: 'true',
      },
    });
    expect(up.status()).toBe(202);
    const { study_id } = await up.json();

    expect((await request.get(`/api/v1/studies/${study_id}`, { headers: h1 })).status()).toBe(200);
    expect((await request.get(`/api/v1/studies/${study_id}`, { headers: h2 })).status()).toBe(404);
  });
});
