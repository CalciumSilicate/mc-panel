import { expect, test } from '@playwright/test'

test('an installed mod can be replaced with a selected compatible version', async ({ page }) => {
  const previous = 'test-mod-2.jar.disabled'
  const filename = 'test-mod-1.jar.disabled'
  const sha1 = 'a'.repeat(40)
  const stopped = {
    id: 1, name: '测试服', server_type: 'fabric', mc_version: '1.21.8', status: 'stopped', protected: false,
  }
  const mod = { id: 'test', name: 'Test Mod', file_name: previous, version: '2.0', enabled: false, loader: 'fabric' }
  let installed = mod
  await page.addInitScript(() => {
    localStorage.setItem('mcpanel:auth-token', 'test')
    localStorage.setItem('mcpanel:last-page', 'mods')
  })
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    let json: unknown = {}
    if (pathname.endsWith('/bootstrap')) json = { needs_setup: false }
    else if (pathname.endsWith('/me')) json = { id: 1, username: 'admin', role: 'admin', verified: true }
    else if (pathname === '/api/servers') json = [stopped, { ...stopped, id: 2, name: '运行中实例', status: 'running' }]
    else if (pathname.startsWith('/api/mods/server/') && !pathname.includes('/installed/')) json = [installed]
    else if (pathname === `/api/mods/server/1/installed/${previous}/versions`) {
      if (request.method() === 'POST') {
        expect(request.postDataJSON()).toEqual({ mc_version: '1.21.8', sha1, source: 'Modrinth', version_id: 'older' })
        installed = { ...mod, file_name: filename, version: '1.0' }
        json = { job_id: 'replace' }
      } else {
        json = { mc_version: '1.21.8', sha1, source: 'Modrinth', versions: [{ id: 'older', version: '1.0', file_name: 'test-mod-1.jar' }] }
      }
    } else if (pathname === '/api/jobs/replace') json = { status: 'done', downloaded: 1, total: 1 }
    await route.fulfill({ json })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '变更模组版本：Test Mod' }).click()
  const dialog = page.getByRole('dialog', { name: '变更模组版本' })
  await expect(dialog.getByText(/当前版本 2\.0/)).toBeVisible()
  await expect(dialog.getByRole('button', { name: '确认替换' })).toBeDisabled()
  await dialog.getByRole('combobox').click()
  await page.getByRole('option', { name: '1.0' }).click()
  await dialog.getByRole('button', { name: '确认替换' }).click()
  await expect(dialog).toHaveCount(0)
  const row = page.getByRole('row').filter({ hasText: filename })
  await expect(row).toBeVisible()
  await expect(row.getByRole('switch')).not.toBeChecked()
})
