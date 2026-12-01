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
  'Settings',
];

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'laptop', width: 1366, height: 768 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'mobile', width: 390, height: 844 },
];

test.describe('Recovery Operations Dashboard — Real Browser E2E', () => {
  test('navigates all 11 sections with zero console/page errors', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (err) => errors.push(err.message));
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.push(msg.text());
    });

    await page.goto('/');
    await expect(page.getByText('API Connected')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Operations Overview' })).toBeVisible();

    for (const label of NAV_LABELS) {
      await page.getByRole('button', { name: label }).click();
      await expect(page.locator('main')).toBeVisible();
    }

    expect(errors).toEqual([]);
  });

  test('executes full E2E recovery lifecycle in browser against real PostgreSQL & Redis', async ({
    page,
  }) => {
    await page.goto('/');
    await expect(page.getByText('API Connected')).toBeVisible();

    // 1. Start Guided Simulation (rate_limit -> reversible recovery)
    await page.getByRole('button', { name: 'E2E Demo' }).click();
    await page.getByRole('button', { name: 'Start Guided Simulation' }).click();
    await expect(page.getByText(/Simulated 'rate_limit' execution/i)).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.getByText(/Enqueued confirmed RCA analysis/i)).toBeVisible();
    await page.screenshot({ path: 'playwright-screenshots/01-demo-simulated.png', fullPage: true });

    // 2. Open RCA page & wait for confirmed RCA, then generate Recovery Proposal
    await page.getByRole('button', { name: 'Root Cause Analysis' }).click();
    await expect(page.getByRole('heading', { name: 'Root Cause Analysis' })).toBeVisible();

    // Poll refresh briefly until RCA worker persists the confirmed report
    for (let i = 0; i < 6; i += 1) {
      const hasRateLimit = await page.locator('tbody tr').first().isVisible().catch(() => false);
      if (hasRateLimit) break;
      await page.waitForTimeout(1000);
      await page.getByRole('button', { name: 'Refresh' }).click();
    }

    const firstRcaRow = page.locator('tbody tr').first();
    await expect(firstRcaRow).toBeVisible();
    await firstRcaRow.click();
    await page.screenshot({ path: 'playwright-screenshots/02-rca-detail.png', fullPage: true });
    await page.getByRole('button', { name: 'Generate Recovery Proposal' }).click();

    // 3. Recovery Center: Approve -> Dry Run -> Execute
    await expect(page.getByRole('heading', { name: 'Recovery Center' })).toBeVisible();
    const firstPropRow = page.locator('tbody tr').first();
    await expect(firstPropRow).toBeVisible();
    await firstPropRow.click();

    await page.getByRole('button', { name: 'Approve' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await page.getByRole('button', { name: 'Confirm approve' }).click();
    await expect(page.getByRole('button', { name: 'Dry Run (Non-Executed)' })).toBeEnabled();

    await page.getByRole('button', { name: 'Dry Run (Non-Executed)' }).click();
    await expect(page.getByText(/Dry-Run Plan \(NON-EXECUTED/i)).toBeVisible();
    await page.screenshot({ path: 'playwright-screenshots/03-recovery-dry-run.png', fullPage: true });

    await page.getByRole('button', { name: 'Execute Simulator Recovery' }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await page.getByRole('button', { name: 'Confirm execute' }).click();

    // 4. Execution History: verify outcome & inspect
    await expect(
      page.getByRole('heading', { name: /Execution History/i }),
    ).toBeVisible({ timeout: 15_000 });
    const firstExecRow = page.locator('tbody tr').first();
    await expect(firstExecRow).toBeVisible();
    await firstExecRow.click();
    await expect(page.getByText('Verification Panel')).toBeVisible();
    await page.screenshot({ path: 'playwright-screenshots/04-execution-verified.png', fullPage: true });

    // 5. Mutation Ledger & Audit Logs
    await page.getByRole('button', { name: 'Mutation Ledger' }).click();
    await expect(page.locator('tbody tr').first()).toBeVisible();
    await page.screenshot({ path: 'playwright-screenshots/05-mutation-ledger.png', fullPage: true });

    await page.getByRole('button', { name: 'Audit Logs' }).click();
    await expect(page.locator('tbody tr').first()).toBeVisible();

    await page.getByRole('button', { name: 'System Health' }).click();
    await expect(page.getByText('recovery_execution_enabled')).toBeVisible();
    await page.screenshot({ path: 'playwright-screenshots/06-system-health.png', fullPage: true });
  });

  for (const vp of VIEWPORTS) {
    test(`responsive layout check at ${vp.name} (${vp.width}x${vp.height})`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto('/');
      await expect(page.getByRole('heading', { name: 'Operations Overview' })).toBeVisible();
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth,
      );
      expect(overflow).toBe(false);
      await page.screenshot({
        path: `playwright-screenshots/responsive-${vp.name}.png`,
        fullPage: true,
      });
    });
  }
});

