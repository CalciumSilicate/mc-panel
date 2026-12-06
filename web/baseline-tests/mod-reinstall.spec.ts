import { expect, test, type Page } from '@playwright/test'

async function mockVersionChange(page: Page, serverType: 'fabric' | 'forge') {
  await page.addInitScript(() => {
    localStorage.setItem('mcpanel:auth-token', 'test')
    localStorage.setItem('mcpanel:last-page', 'servers')
  })
  let server = {
    id: 1, name: '迁移实例', server_type: serverType, mc_version: '26.2', loader_version: 'loader',
    status: 'stopped', port: 25565, min_memory: '1G', max_memory: '2G', startup_commands: [],
    protected: false, group_id: null, extra_jvm_args: '', java_path_override: '',
  }
  const rows = [
    { name: 'Server API', file_name: 'api-old.jar', current_file_name: 'api-old.jar', status: 'available', source: 'Modrinth', version: '2', detail: '', duplicate_count: 2 },
    { name: 'Map Tools', file_name: 'map-old.jar', current_file_name: 'map-old.jar', status: 'available', source: 'CurseForge', version: '4', detail: '' },
    { name: 'Local Rules', file_name: 'local.jar', current_file_name: 'local.jar', status: 'unknown', source: '', version: null, detail: 'Modrinth 和 CurseForge 均未识别' },
    { name: 'MiniBlocks', file_name: 'mini.jar', current_file_name: 'mini.jar', status: 'missing', source: 'Modrinth', version: null, detail: '' },
  ]
  const calls = { scans: 0, selections: [] as string[][] }
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    let json: unknown = {}
    if (path.endsWith('/bootstrap')) json = { needs_setup: false }
    else if (path.endsWith('/me')) json = { id: 1, username: 'admin', role: 'admin', verified: true }
    else if (path === '/api/servers') json = [server]
    else if (path === '/api/servers/1' && request.method() === 'PATCH') {
      server = { ...server, ...request.postDataJSON() }
      json = server
    }
    else if (path.endsWith('/versions')) json = { versions: ['26.2', '1.21.8'] }
    else if (path.endsWith('/loaders')) json = { versions: ['loader'] }
    else if (path.endsWith('/properties')) json = { properties: {} }
    else if (path.endsWith('/settings')) json = { java_installs: [] }
    else if (path.endsWith('/groups')) json = []
    else if (path === '/api/mods/server/1') json = rows
    else if (path.endsWith('/reinstall/check')) {
      calls.scans++
      expect(request.postDataJSON()).toEqual({ mc_version: '1.21.8' })
      json = { plan_id: 'plan', rows }
    }
    else if (path.endsWith('/reinstall')) {
      const body = request.postDataJSON()
      expect(body.plan_id).toBe('plan')
      expect(body.retry).toBe(false)
      calls.selections.push(body.selected)
      json = { job_id: 'job' }
    }
    else if (path.endsWith('/jobs/job')) json = {
      status: 'done', downloaded: 4, total: 4, result: [
        { ...rows[0], status: 'installed', current_file_name: 'api-new.jar', duplicate_count: 0, detail: '已合并 3 份同一模组' },
        { ...rows[1], status: 'skipped', current_file_name: 'map-old.jar.disabled' },
        { ...rows[2], current_file_name: 'local.jar.disabled' },
        { ...rows[3], current_file_name: 'mini.jar.disabled' },
      ],
    }
    await route.fulfill({ json })
  })
  await page.goto('/')
  await page.getByRole('row').filter({ hasText: '迁移实例' }).getByTitle('编辑', { exact: true }).click()
  const edit = page.getByRole('dialog')
  await edit.getByLabel('Minecraft 版本', { exact: true }).click()
  await page.getByRole('option', { name: '1.21.8', exact: true }).click()
  await edit.getByRole('button', { name: '保存', exact: true }).click()
  await expect(edit.getByRole('heading', { name: '检查模组兼容性' })).toBeVisible()
  return calls
}

test('a Fabric version change shows a read-only plan before applying the selected replacements', async ({ page }) => {
  const calls = await mockVersionChange(page, 'fabric')
  const dialog = page.getByRole('dialog')
  expect(calls.scans).toBe(0)

  await dialog.getByRole('button', { name: '检查可用版本' }).click()
  await expect(dialog.getByRole('list', { name: '模组兼容清单' })).toBeVisible()
  await expect(dialog.getByRole('checkbox', { name: /重装 Server API/ })).toHaveCount(1)
  await expect(dialog.getByText(/3 份旧文件，确认后合并/)).toBeVisible()
  expect(calls.selections).toEqual([])
  await dialog.getByRole('checkbox', { name: /重装 Map Tools/ }).click()
  await dialog.getByRole('button', { name: '重装选中的 1 个' }).click()

  const results = dialog.getByRole('list', { name: '模组重装结果' })
  for (const text of ['已重装', '未选择', '无兼容版本', '来源未识别', 'local.jar.disabled']) {
    await expect(results.getByText(text, { exact: true })).toBeVisible()
  }
  await expect(results.getByText(/已合并 3 份同一模组/)).toBeVisible()
  expect(calls.selections).toEqual([['api-old.jar']])
  await dialog.getByRole('button', { name: '完成', exact: true }).click()
  await expect(dialog).toHaveCount(0)
})

test('a Forge version change can be saved and the compatibility check skipped', async ({ page }) => {
  const calls = await mockVersionChange(page, 'forge')
  await page.getByRole('button', { name: '暂不重装' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('row').filter({ hasText: '迁移实例' })).toContainText('1.21.8')
  expect(calls).toEqual({ scans: 0, selections: [] })
})
