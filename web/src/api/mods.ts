import { apiRequest, apiUpload } from '@/api/client'

/** 模组管理(本地 + Modrinth)。 */

export interface InstalledMod {
  file_name: string
  id: string
  name: string
  version: string
  loader: string
  size: number
  enabled: boolean
}

export interface ModrinthHit {
  project_id: string
  slug: string
  title: string
  description: string
  downloads: number
  icon_url: string | null
}

export interface ModrinthVersion {
  id: string
  name: string
  version_number: string
  game_versions: string[]
  loaders: string[]
  date_published: string
}

export interface CopyResult {
  name: string
  status: 'ok' | 'error'
  detail: string
}

export function copyModsTo(serverId: number, targets: number[]): Promise<{ results: CopyResult[] }> {
  return apiRequest(`/mods/server/${serverId}/copy-to`, { method: 'POST', body: JSON.stringify({ targets }) })
}

export function listMods(serverId: number): Promise<InstalledMod[]> {
  return apiRequest<InstalledMod[]>(`/mods/server/${serverId}`)
}

export interface InstalledModVersions {
  mc_version: string
  sha1: string
  source: '' | 'Modrinth' | 'CurseForge'
  versions: { id: string; version: string; file_name: string }[]
}

export function listInstalledModVersions(serverId: number, fileName: string, signal: AbortSignal) {
  return apiRequest<InstalledModVersions>(`/mods/server/${serverId}/installed/${encodeURIComponent(fileName)}/versions`, { signal })
}

export function changeInstalledModVersion(serverId: number, fileName: string, selection: {
  version_id: string; mc_version: string; sha1: string; source: 'Modrinth' | 'CurseForge'
}) {
  return apiRequest<{ job_id: string }>(`/mods/server/${serverId}/installed/${encodeURIComponent(fileName)}/versions`, {
    method: 'POST', body: JSON.stringify(selection),
  })
}

export interface ModReinstallRow {
  name: string
  file_name: string
  current_file_name: string
  status: 'available' | 'installed' | 'skipped' | 'missing' | 'unknown' | 'unchecked' | 'manual' | 'lookup_failed' | 'install_failed' | 'disable_failed'
  source: string
  version: string | null
  detail: string
  duplicate_count?: number
}

export interface ModReinstallPlan {
  plan_id: string
  rows: ModReinstallRow[]
}

export function checkModReinstall(serverId: number, mcVersion: string): Promise<ModReinstallPlan> {
  return apiRequest(`/mods/server/${serverId}/reinstall/check`, {
    method: 'POST', body: JSON.stringify({ mc_version: mcVersion }),
  })
}

export function reinstallMods(serverId: number, planId: string, selected: string[], retry: boolean) {
  return apiRequest<{ job_id: string }>(`/mods/server/${serverId}/reinstall`, {
    method: 'POST', body: JSON.stringify({ plan_id: planId, selected, retry }),
  })
}

export function switchMod(serverId: number, fileName: string, enable: boolean) {
  return apiRequest(
    `/mods/server/${serverId}/switch/${encodeURIComponent(fileName)}?enable=${enable}`,
    { method: 'POST', body: '{}' },
  )
}

export function deleteMod(serverId: number, fileName: string) {
  return apiRequest(`/mods/server/${serverId}/${encodeURIComponent(fileName)}`, { method: 'DELETE' })
}

export function uploadMod(serverId: number, file: File) {
  const fd = new FormData()
  fd.append('file', file)
  return apiUpload<{ file_name: string }>(`/mods/server/${serverId}/upload`, fd)
}

export function searchModrinth(params: {
  q: string
  mcVersion?: string
  loader?: string
  limit?: number
}): Promise<ModrinthHit[]> {
  const qs = new URLSearchParams({ q: params.q })
  if (params.mcVersion) qs.set('mc_version', params.mcVersion)
  if (params.loader) qs.set('loader', params.loader)
  if (params.limit) qs.set('limit', String(params.limit))
  return apiRequest<ModrinthHit[]>(`/mods/search?${qs.toString()}`)
}

export function modVersions(projectId: string, mcVersion?: string, loader?: string): Promise<ModrinthVersion[]> {
  const qs = new URLSearchParams({ project_id: projectId })
  if (mcVersion) qs.set('mc_version', mcVersion)
  if (loader) qs.set('loader', loader)
  return apiRequest<ModrinthVersion[]>(`/mods/versions?${qs.toString()}`)
}

export function installMod(serverId: number, versionId: string) {
  return apiRequest<{ job_id: string }>(`/mods/server/${serverId}/install`, {
    method: 'POST',
    body: JSON.stringify({ version_id: versionId }),
  })
}

// ---- 本地中央库 ----
export function listLibrary(): Promise<InstalledMod[]> {
  return apiRequest<InstalledMod[]>('/mods/library')
}

export function uploadToLibrary(file: File) {
  const fd = new FormData()
  fd.append('file', file)
  return apiUpload<{ file_name: string }>('/mods/library/upload', fd)
}

export function deleteFromLibrary(fileName: string) {
  return apiRequest(`/mods/library/${encodeURIComponent(fileName)}`, { method: 'DELETE' })
}

export function installFromLibrary(serverId: number, fileName: string) {
  return apiRequest<{ file_name: string }>(`/mods/server/${serverId}/install-from-library`, {
    method: 'POST',
    body: JSON.stringify({ file_name: fileName }),
  })
}

export function replaceLibraryFile(fileName: string, file: File) {
  const fd = new FormData()
  fd.append('file', file)
  return apiUpload<{ file_name: string }>(`/mods/library/${encodeURIComponent(fileName)}/replace`, fd)
}
