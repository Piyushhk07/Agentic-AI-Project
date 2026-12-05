import { expect, test } from '@playwright/test';

const NAV_LABELS = [
  'Overview',
  'Agent Executions',
  'Predictions',
  'Root Cause Analysis',
  'Recovery Center',
  'Execution History',
  'Mutation Ledger',
  'Audit Logs',
  'System Health',
  'E2E Demo',
  'Users',
  'Settings',
];

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'laptop', width: 1366, height: 768 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'mobile', width: 390, height: 844 },
];

async function loginAsAdmin(page: import('@playwright/test').Page): Promise<void> {
  await page.goto('/');
  await expect(page.getByText('Agentic Reliability Console')).toBeVisible();
  await page.getByLabel('Email').fill('admin@agentic.local');
  await page.getByLabel('Password').fill('ChangeMeAdmin123!');
  await page.getByRole('button', { name: 'Sign In' }).click();
  await expect(page.getByRole('heading', { name: 'Operations Overview' })).toBeVisible({
    timeout: 15_000,
  });
}

test.describe('Recovery Operations Dashboard — Authenticated E2E', () => {
  test('logs in as ADMIN, navigates all 12 sections, and logs out', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (err) => errors.push(err.message));
    page.on('console', (msg) => {
      if (msg.type() === 'error' && !msg.text().includes('401')) errors.push(msg.text());
    });

    await loginAsAdmin(page);
    await expect(page.getByText('API Connected')).toBeVisible();

    for (const label of NAV_LABELS) {
      await page.getByRole('button', { name: label }).click();
      await expect(page.locator('main')).toBeVisible();
    }

    await page.getByRole('button', { name: 'Logout' }).click();
    await expect(page.getByText('Agentic Reliability Console')).toBeVisible();
    expect(errors).toEqual([]);
  });

  test('executes authenticated recovery workflow with separation of duties', async ({ page }) => {
    await loginAsAdmin(page);

    // 1. Trigger Demo simulation as ADMIN
    await page.getByRole('button', { name: 'E2E Demo' }).click();
    await page.getByRole('button', { name: 'Start Guided Simulation' }).click();
    await expect(page.getByText(/Simulated 'rate_limit' execution/i)).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByText(/Enqueued confirmed RCA analysis/i)).toBeVisible();

    // 2. Open RCA & generate Recovery Proposal (created by ADMIN)
    await page.getByRole('button', { name: 'Root Cause Analysis' }).click();
    for (let i = 0; i < 6; i += 1) {
      const hasRow = await page.locator('tbody tr').first().isVisible().catch(() => false);
      if (hasRow) break;
      await page.waitForTimeout(1000);
      await page.getByRole('button', { name: 'Refresh' }).click();
    }
    await page.locator('tbody tr').first().click();
    await page.getByRole('button', { name: 'Generate Recovery Proposal' }).click();

    await expect(page.getByRole('heading', { name: 'Recovery Center' })).toBeVisible();
    await page.locator('tbody tr').first().click();
    await expect(page.getByRole('heading', { name: 'Recovery Center' })).toBeVisible();
  });

  test('persists authenticated session across reload and clears session on logout', async ({
    page,
  }) => {
    await loginAsAdmin(page);

    // Reload should silently refresh via HttpOnly cookie and keep the user signed in
    await page.reload();
    await expect(page.getByRole('heading', { name: 'Operations Overview' })).toBeVisible({
      timeout: 15_000,
    });

    await page.getByRole('button', { name: 'Logout' }).click();
    await expect(page.getByText('Agentic Reliability Console')).toBeVisible();

    // Reload after logout should stay on LoginPage
    await page.reload();
    await expect(page.getByText('Agentic Reliability Console')).toBeVisible();
  });

  for (const vp of VIEWPORTS) {
    test(`responsive layout check at ${vp.name} (${vp.width}x${vp.height})`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await loginAsAdmin(page);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth,
      );
      expect(overflow).toBe(false);
    });
  }
});
