import { useState } from 'react'
import { Download, Loader2 } from 'lucide-react'

import { ApiError } from '@/api/client'
import { pollJob } from '@/api/jobs'
import { changeInstalledModVersion, listInstalledModVersions, type InstalledMod } from '@/api/mods'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useResource } from '@/lib/use-resource'

export function InstalledModVersionDialog({ serverId, mod, readOnly, onClose, onChanged }: {
  serverId: number
  mod: InstalledMod
  readOnly: boolean
  onClose: () => void
  onChanged: (version: string) => void
}) {
  const versions = useResource(signal => listInstalledModVersions(serverId, mod.file_name, signal), [serverId, mod.file_name])
  const [selected, setSelected] = useState('')
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [jobId, setJobId] = useState<string | null>(null)
  const choice = versions.data?.versions.find(version => version.id === selected)

  const apply = async () => {
    const catalog = versions.data
    if (!choice || !catalog?.source || busy || (!jobId && readOnly)) return
    setBusy(true)
    setError('')
    setProgress(null)
    try {
      const id = jobId ?? (await changeInstalledModVersion(serverId, mod.file_name, {
        mc_version: catalog.mc_version, sha1: catalog.sha1, source: catalog.source, version_id: choice.id,
      })).job_id
      setJobId(id)
      const finished = await pollJob(id, setProgress)
      setJobId(null)
      if (finished.status === 'done') onChanged(choice.version)
      else setError(finished.message || '模组版本变更失败')
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 404) setJobId(null)
      setError(cause instanceof ApiError ? cause.message : '连接中断，请重试')
    } finally {
      setBusy(false)
    }
  }

  const retryLookup = () => {
    setError('')
    setSelected('')
    versions.refresh()
  }

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent className="w-[calc(100%-1rem)] rounded-lg" onInteractOutside={event => event.preventDefault()}
        onEscapeKeyDown={event => { if (busy) event.preventDefault() }}>
        <DialogHeader className="pr-5">
          <DialogTitle>变更模组版本</DialogTitle>
          <DialogDescription className="break-words">
            {mod.name}{mod.version && ` · 当前版本 ${mod.version}`}
          </DialogDescription>
        </DialogHeader>

        {versions.loading ? <p role="status" className="flex items-center gap-2 py-2 text-sm text-muted-foreground">
          <Loader2 aria-hidden="true" className="size-4 motion-safe:animate-spin" />正在查找兼容版本…
        </p> : versions.error ? <p role="alert" className="text-sm text-destructive">{versions.error}</p>
          : versions.data?.versions.length ? (
            <div className="space-y-2">
              <Label htmlFor="installed-mod-version">目标版本</Label>
              <Select value={selected} onValueChange={value => { setSelected(value); setError('') }}
                disabled={busy || !!jobId || readOnly}>
                <SelectTrigger id="installed-mod-version" className="min-w-0">
                  <SelectValue placeholder="选择版本" />
                </SelectTrigger>
                <SelectContent className="max-h-72">
                  {versions.data.versions.map(version => <SelectItem key={version.id} value={version.id}>{version.version}</SelectItem>)}
                </SelectContent>
              </Select>
              {choice && <p className="break-all text-xs text-muted-foreground">{choice.file_name}</p>}
              <p className="text-sm text-muted-foreground">
                {versions.data.source} · Minecraft {versions.data.mc_version}。替换后保留当前的{mod.enabled ? '启用' : '禁用'}状态。
              </p>
            </div>
          ) : <p className="py-2 text-sm text-muted-foreground">
            {versions.data?.source ? '当前游戏版本和加载器没有其他可下载版本。' : '在线来源未识别此 JAR。可从已安装列表上传所需版本。'}
          </p>}

        {readOnly && !busy && !jobId && <p className="text-sm text-muted-foreground">请在实例停止且可编辑时重试。</p>}
        {busy && <div role="status" className="space-y-2 text-sm">
          <span>{progress === null ? '正在准备替换…' : `正在下载 · ${progress}%`}</span>
          {progress !== null && <Progress value={progress} aria-label="下载进度" />}
        </div>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}

        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={busy}>{jobId ? '关闭' : '取消'}</Button>
          {!jobId && (versions.error || error) && <Button variant="outline" onClick={retryLookup} disabled={busy || readOnly}>重新查询</Button>}
          {!versions.error && !!versions.data?.versions.length && (
            <Button onClick={() => void apply()} disabled={busy || !choice || (!jobId && readOnly)}>
              {busy ? <Loader2 aria-hidden="true" className="size-4 motion-safe:animate-spin" /> : <Download aria-hidden="true" className="size-4" />}
              {jobId ? '继续查看进度' : error ? '重试替换' : '确认替换'}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
