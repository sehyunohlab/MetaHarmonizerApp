// Prints what a person sees in the browser. Usage: node browser.mjs ACTION [EMAIL PASSWORD] [SHOT]
import { chromium } from '@playwright/test';
const [action, email, password, shot = action] = process.argv.slice(2);
const origin = process.env.ORIGIN;
const browser = await chromium.launch();
const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
const say = (label, text) => console.log(`${label}: ${(text || '').replace(/\s+/g, ' ').trim().slice(0, 700)}`);
const signIn = async () => {
  await page.goto(`${origin}/login`);
  await page.locator('input[type="email"]').first().fill(email);
  await page.locator('input[type="password"]').first().fill(password);
  await page.locator('button[type="submit"]').first().click();
};
try {
  if (action === 'open') {
    try {
      const answer = await page.goto(process.env.URL || origin, { timeout: 30000 });
      say('HTTP', `${answer.status()} ${await page.title()}`);
    } catch (error) {
      say('browser error', error.message.split('\n')[0]);
      await page.waitForTimeout(500);
      say('on screen', await page.locator('body').innerText().catch(() => ''));
    }
  } else if (action === 'login') {
    await signIn();
    const alert = page.getByRole('alert').first();
    await Promise.race([alert.waitFor({ timeout: 40000 }), page.waitForURL((u) => !u.pathname.endsWith('/login'), { timeout: 40000 })]).catch(() => {});
    say('address', page.url());
    if (await alert.isVisible()) say('on screen', await alert.innerText());
  } else if (action === 'register') {
    await page.goto(`${origin}/register`);
    await page.locator('input[name="name"]').fill('Test Person');
    await page.locator('input[type="email"]').first().fill(email);
    await page.locator('input[type="password"]').first().fill(password);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForTimeout(6000);
    say('on screen', await page.locator('form .text-rose-700, .text-center p').first().innerText().catch(() => page.locator('body').innerText()));
  } else if (action === 'forgot') {
    await page.goto(`${origin}/forgot`);
    await page.locator('input[type="email"]').first().fill(email);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForTimeout(12000);
    say('on screen', await page.locator('#root').innerText());
  } else if (action === 'upload') {
    await signIn();
    await page.waitForURL((u) => !u.pathname.endsWith('/login'), { timeout: 20000 });
    await page.goto(`${origin}/upload`);
    const close = page.getByRole('button', { name: 'Close showcase' });
    if (await close.isVisible().catch(() => false)) await close.click();
    await page.locator('input[type="file"]').first().setInputFiles({ name: 'study.csv', mimeType: 'text/csv', buffer: Buffer.from(`sample_id,sex\nS${Date.now()},male\n`) });
    const consent = page.getByRole('button', { name: 'I understand, continue' });
    await consent.waitFor({ timeout: 5000 }).then(() => consent.click()).catch(() => {});
    await page.waitForTimeout(Number(process.env.BEFORE_UPLOAD || 0));
    await page.getByRole('button', { name: 'Run harmonization' }).click({ timeout: 15000 });
    await page.waitForTimeout(Number(process.env.WAIT || 15000));
    const failed = page.locator('p.text-rose-700');
    for (const text of await failed.allInnerTexts()) say('on screen', text);
    say('jobs', (await page.locator('li:has-text("study")').allInnerTexts()).join(' | '));
  }
  await page.screenshot({ path: `../shots/${shot}.png` });
} finally {
  await browser.close();
}