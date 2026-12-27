import { expect, test } from "./test";
import { apiDelete, base, seedSession } from "./helpers";
import { sessionRef } from "../src/hostTransport";

test("location icons preserve names and expose remote identity, disconnection and recovery", async ({ page }) => {
  const key = await seedSession("location-local", { name: "local-reviewer", runtime: "codex" });
  try {
    await page.addInitScript(() => {
      window.__rubbertermDesktop = { currentTarget: "local", selectedSession: "location-local", targets: [{ id: "local", name: "This Mac" }, { id: "build", name: "Remote — Build server" }] };
      window.webkit = { messageHandlers: { launchRequest: { postMessage: async (message: unknown) => {
        if (localStorage.getItem('probe.remoteOffline')) throw new Error('Disconnected');
        const path = (message as { params?: { path?: string } }).params?.path;
        if (!['/sessions', '/tree', '/approvals', '/session-inbox-counts'].includes(path ?? '')) return { status: 404, body: '{"error":"Not in fixture"}' };
        return { status: 200, body: JSON.stringify({ nodes: [], sessions: [{ session_key: "location-local", name: "remote-reviewer", state: "idle", started_at: 1, updated_at: Date.now(), event_count: 2, test: true }], counts: {}, requests: [], approvals: [] }) };
      } } } };
    });
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.emulateMedia({ colorScheme: "dark" });
    await page.route('**/relay', route => route.fulfill({json:{notes:[{id:'remote-location-choice',session_key:sessionRef("build", "location-local"),name:'remote-reviewer',kind:'choice',status:'open',created_at:Date.now(),questions:[{question:'Continue the remote task?',options:['Yes','No']}]}],rules:[],open:1}}));
    await page.goto(base());
    const local = page.locator('.rd-row', { has: page.locator('.rd-row-name', { hasText: 'local-reviewer' }) });
    const remote = page.locator('.rd-row', { has: page.locator('.rd-row-name', { hasText: 'remote-reviewer' }) });
    const computer = local.getByRole('group', { name: 'This Mac', exact: true });
    const cloud = remote.getByRole('group', { name: 'Remote · Build server', exact: true });
    await expect(computer).toBeVisible(); await expect(cloud).toBeVisible();
    await expect(page.locator('.rd-host-label')).toHaveCount(0);
    await cloud.hover();
    expect(await cloud.evaluate(node => getComputedStyle(node, '::after').visibility)).toBe('visible');
    await computer.focus();
    expect(await computer.evaluate(node => getComputedStyle(node, '::after').content)).toContain('This Mac');
    for (const mode of ['compact', 'standard', 'relaxed']) {
      await page.getByRole('button', { name: 'Settings', exact: true }).click();
      await page.getByRole('combobox', { name: 'Sidebar density' }).selectOption(mode);
      await page.keyboard.press('Escape');
      const box = (await cloud.boundingBox())!, name = (await remote.locator('.rd-row-name').boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(name.x);
      expect(name.width).toBeGreaterThan(100);
      await page.screenshot({ path: `/tmp/session-location-${mode}-implemented.png` });
    }
    await page.locator('.rd-topbar').getByRole('button', { name: /^Fleet monitor/ }).click();
    // The Fleet monitor shows the ducks on Agent fleet and Needs you in a window.
    const fleetTab = page.getByRole('tab', { name: 'Agent fleet', exact: true });
    const openNeeds = async () => {
      await page.getByRole('tab', { name: 'Ask Oracle', exact: true }).click();
      await page.getByRole('button', { name: 'Open Needs you' }).click();
    };
    await fleetTab.click();
    const oracleLocal = page.locator('.rd-tower-duck', { hasText: 'local-reviewer' });
    const oracleRemote = page.locator('.rd-tower-duck', { hasText: 'remote-reviewer' });
    await expect(oracleLocal).toBeVisible();
    await expect(oracleLocal.locator('.rd-location-cloud')).toHaveCount(0);
    await expect(oracleRemote.locator('.rd-location-cloud')).toBeVisible();
    await expect(oracleRemote).toHaveAccessibleName(/Remote · Build server/);
    await expect(oracleRemote.locator('[tabindex]')).toHaveCount(0);
    const cloudBox = (await oracleRemote.locator('.rd-location-cloud').boundingBox())!;
    const labelBox = (await oracleRemote.locator('.rd-tower-duck-name').boundingBox())!;
    expect(cloudBox.y + cloudBox.height).toBeLessThanOrEqual(labelBox.y + 1);
    await oracleRemote.hover();
    await expect(page.getByRole('tooltip')).toContainText('Remote · Build server');
    await page.mouse.move(0,0);
    await oracleRemote.focus();
    await expect(page.getByRole('tooltip')).toContainText('Remote · Build server');
    // Finish the keyboard-tooltip check before clicking another control that
    // the focused card can cover when earlier tests leave a longer agent list.
    await fleetTab.focus();
    await expect(page.getByRole('tooltip')).toHaveCount(0);
    await openNeeds();
    const need = page.locator('.rd-tower-need', {hasText:'remote-reviewer'});
    await expect(need.locator('.rd-location-cloud')).toBeVisible();
    await expect(need.locator('[tabindex]')).toHaveCount(0);
    await expect(need.locator('[aria-label="Remote · Build server"]')).toHaveCount(1);
    await need.locator('.rd-session-location').hover();
    expect(await need.locator('.rd-session-location').evaluate(n=>getComputedStyle(n,'::after').visibility)).toBe('visible');
    await page.mouse.move(0,0);
    await need.getByRole('button', { name: /terminal/ }).focus();
    await page.screenshot({path:'/tmp/needs-focus.png'});
    expect(await need.locator('.rd-session-location').evaluate(n=>getComputedStyle(n,'::after').visibility), 'Needs-you host tooltip visible on keyboard focus').toBe('visible');
    await page.keyboard.press('Escape');
    await fleetTab.click();
    await oracleRemote.click();
    await expect(page.getByRole('dialog', { name: 'remote-reviewer details' })).toContainText('Remote · Build server');
    await page.keyboard.press('Escape');
    await page.mouse.move(0, 0);
    await page.screenshot({ path: '/tmp/oracle-remote-cloud.png' });
    await page.evaluate(() => { localStorage.setItem('probe.remoteOffline', 'true'); window.dispatchEvent(new Event('remote-sessions-refresh')); });
    const disconnected = remote.getByRole('group', { name: 'Remote · Build server · Disconnected', exact: true });
    await expect(oracleRemote).toHaveAccessibleName(/Disconnected/);
    await expect(oracleRemote.locator('.rd-location-cloud path')).toHaveCount(2);
    await openNeeds();
    await expect(need.locator('.rd-location-cloud path')).toHaveCount(2);
    await expect(need.locator('.rd-session-location[aria-label]')).toHaveAttribute('aria-label','Remote · Build server · Disconnected');
    await page.screenshot({ path: '/tmp/oracle-remote-cloud-offline.png' });
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: '← Sessions', exact: true }).click();
    await expect(disconnected).toBeVisible();
    await expect(remote.locator('.rd-location-cloud path')).toHaveCount(2);
    await expect(computer).toBeVisible();
    await disconnected.focus();
    await page.screenshot({ path: '/tmp/session-location-offline-implemented.png' });
    await page.evaluate(() => { localStorage.removeItem('probe.remoteOffline'); window.dispatchEvent(new Event('remote-sessions-refresh')); });
    await expect(cloud).toBeVisible();
    await page.locator('.rd-topbar').getByRole('button', { name: /^Fleet monitor/ }).click();
    await fleetTab.click();
    await expect(oracleRemote).not.toHaveAccessibleName(/Disconnected/);
    await expect(oracleRemote.locator('.rd-location-cloud path')).toHaveCount(1);
    await page.getByRole('button', { name: '← Sessions', exact: true }).click();
    await expect(remote.locator('.rd-location-cloud path')).toHaveCount(1);
    await expect(page.locator('.rd-row-name', { hasText: 'remote-reviewer' })).toHaveCount(1);
  } finally { await apiDelete(`/sessions/${key}`); }
});
