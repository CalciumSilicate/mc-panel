import { useEffect, useRef, useState } from 'react'
import { AlertCircle, ArrowRight, Check, LoaderCircle } from 'lucide-react'
import { ApiError } from '@/api/client'
import { pollJob } from '@/api/jobs'
import { checkModReinstall, listMods, reinstallMods, type ModReinstallPlan, type ModReinstallRow } from '@/api/mods'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Progress } from '@/components/ui/progress'
import { cn } from '@/lib/utils'

export interface ModReinstallTarget {
  serverId: number
  name: string
  loader: 'fabric' | 'forge'
  previousVersion: string
  mcVersion: string
}

const statusLabels: Record<ModReinstallRow['status'], string> = {
  available: '可重装',
  installed: '已重装',
  skipped: '未选择',
  missing: '无兼容版本',
  unknown: '来源未识别',
  unchecked: '来源未完整检查',
  manual: '需手动处理',
  lookup_failed: '来源查询失败',
  install_failed: '重装失败',
  disable_failed: '禁用失败',
}

const needsRetry = (row: ModReinstallRow) => row.status === 'lookup_failed' || row.status === 'install_failed'

export function ModReinstallDialog({ target, onClose }: { target: ModReinstallTarget; onClose: () => void }) {
  const [total, setTotal] = useState<number | null>(null)
  const [plan, setPlan] = useState<ModReinstallPlan | null>(null)
  const [selected, setSelected] = useState(new Set<string>())
  const [result, setResult] = useState<ModReinstallRow[] | null>(null)
  const [busy, setBusy] = useState<'checking' | 'installing' | null>(null)
  const [error, setError] = useState('')
  const [jobId, setJobId] = useState<string | null>(null)
  const [progress, setProgress] = useState<number | null>(null)
  const active = useRef(false)
  const closeRef = useRef(onClose)
  const titleRef = useRef<HTMLHeadingElement>(null)
  const loader = target.loader === 'fabric' ? 'Fabric' : 'Forge'
  const rows = result ?? plan?.rows
  const count = rows?.filter(row => row.status === (result ? 'installed' : 'available')).length ?? 0

  useEffect(() => {
    active.current = true
    let cancelled = false
    listMods(target.serverId).then(mods => {
      if (cancelled) return
      if (mods.length === 0) closeRef.current()
      else setTotal(mods.length)
    }).catch(() => {
      // The compatibility check can still be requested when the initial count fails.
    })
    return () => { cancelled = true; active.current = false }
  }, [target.serverId])

  useEffect(() => {
    closeRef.current = onClose
  }, [onClose])

  useEffect(() => {
    if (plan || result || busy) titleRef.current?.focus({ preventScroll: true })
  }, [plan, result, busy])

  const check = async () => {
    if (busy) return
    setBusy('checking')
    setError('')
    setJobId(null)
    setPlan(null)
    setResult(null)
    try {
      const next = await checkModReinstall(target.serverId, target.mcVersion)
      if (!active.current) return
      if (next.rows.length === 0) {
        onClose()
        return
      }
      setSelected(new Set(next.rows.filter(row => row.status === 'available').map(row => row.file_name)))
      setPlan(next)
    } catch (cause) {
      if (active.current) setError(cause instanceof ApiError ? cause.message : '检查失败，请重试')
    } finally {
      if (active.current) setBusy(null)
    }
  }

  const watch = async (id: string) => {
    const job = await pollJob<ModReinstallRow[]>(id, value => {
      if (active.current) setProgress(value)
    })
    if (!active.current) return
    setJobId(null)
    if (job.status === 'done' && job.result) setResult(job.result)
    else setError(job.message || '无法读取安装结果，请重新检查兼容性')
  }

  const install = async (retry: boolean) => {
    if (!plan || busy) return
    setBusy('installing')
    setProgress(null)
    setError('')
    try {
      const id = jobId ?? (await reinstallMods(target.serverId, plan.plan_id, retry ? [] : [...selected], retry)).job_id
      if (!active.current) return
      setJobId(id)
      await watch(id)
    } catch (cause) {
      if (active.current) {
        if (cause instanceof ApiError && cause.status === 404) setJobId(null)
        setError(cause instanceof ApiError ? cause.message : '连接中断，请重试')
      }
    } finally {
      if (active.current) setBusy(null)
    }
  }

  const toggle = (fileName: string, checked: boolean) => setSelected(current => {
    const next = new Set(current)
    if (checked) next.add(fileName)
    else next.delete(fileName)
    return next
  })

  let title = '检查模组兼容性'
  if (busy === 'checking') title = '正在检查兼容性'
  else if (busy === 'installing') title = '正在重装模组'
  else if (result) title = count === result.length ? '模组重装完成' : '模组重装结束，部分项目需处理'
  else if (plan) title = '选择要重装的模组'

  return (
    <Dialog open onOpenChange={open => { if (!open && !busy && !jobId) onClose() }}>
      <DialogContent
        className="w-[calc(100%-1rem)] gap-4 rounded-lg p-4 sm:max-w-2xl sm:p-6 [&>button:last-child]:hidden"
        onInteractOutside={event => event.preventDefault()}
        onEscapeKeyDown={event => { if (busy || jobId) event.preventDefault() }}
      >
        <DialogHeader>
          <DialogTitle ref={titleRef} tabIndex={-1} className="focus:outline-none">{title}</DialogTitle>
          <DialogDescription>
            {target.name} · {loader} · Minecraft {target.mcVersion}
          </DialogDescription>
        </DialogHeader>

        {busy ? (
          <div role="status" className="space-y-3 py-2">
            <p className="flex items-center gap-2 text-sm">
              <LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />
              {busy === 'checking' ? '正在从 Modrinth 和 CurseForge 查找匹配版本…'
                : progress === null ? '正在等待核心就绪或准备安装…'
                  : progress === 100 ? '正在应用模组变更…' : `正在准备模组文件 · ${progress}%`}
            </p>
            {busy === 'installing' && progress !== null && <Progress value={progress} aria-label="模组文件准备进度" />}
          </div>
        ) : rows ? (
          <div className="space-y-3">
            {!result && (
              <div className="flex items-center gap-2 border-b pb-2 text-xs text-muted-foreground">
                <span>检查完成</span><ArrowRight className="size-3.5" aria-hidden="true" /><span className="font-medium text-foreground">确认重装</span>
              </div>
            )}
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm font-medium">
              <span className="flex items-center gap-1.5 text-emerald-700 dark:text-emerald-400">
                <Check className="size-4" aria-hidden="true" />{count} 个{result ? '已重装' : '可重装'}
              </span>
              {rows.length > count && (
                <span className="flex items-center gap-1.5 text-amber-800 dark:text-amber-300">
                  <AlertCircle className="size-4" aria-hidden="true" />{rows.length - count} 个需处理
                </span>
              )}
            </div>
            <ul aria-label={result ? '模组重装结果' : '模组兼容清单'} className="max-h-[min(44dvh,24rem)] divide-y overflow-y-auto rounded-md border">
              {rows.map(row => {
                const choice = !result && row.status === 'available' && !jobId
                const fileName = result ? row.current_file_name : row.file_name
                const copies = !result && row.duplicate_count ? `${row.duplicate_count + 1} 份旧文件，确认后合并` : ''
                const detail = [row.source, row.version && ['available', 'installed'].includes(row.status) ? row.version : '', copies, row.detail]
                  .filter(Boolean).join(' · ')
                return (
                  <li key={row.file_name} className="flex items-start justify-between gap-2 px-3 py-2.5">
                    <div className="flex min-w-0 items-start gap-2">
                      {choice && (
                        <Checkbox
                          className="mt-0.5 shrink-0"
                          aria-label={`重装 ${row.name}（${row.file_name}）`}
                          checked={selected.has(row.file_name)}
                          onCheckedChange={checked => toggle(row.file_name, checked === true)}
                        />
                      )}
                      <div className="min-w-0 text-sm">
                        <p className="break-all font-medium">{row.name}</p>
                        {detail && <p className="break-words text-xs text-muted-foreground">{detail}</p>}
                        {row.name !== fileName && <p className="break-all text-xs text-muted-foreground">{fileName}</p>}
                      </div>
                    </div>
                    <span className={cn(
                      'shrink-0 text-right text-xs font-medium',
                      ['installed', 'available'].includes(row.status) ? 'text-emerald-700 dark:text-emerald-400'
                        : needsRetry(row) || row.status === 'disable_failed' ? 'text-red-700 dark:text-red-300'
                          : 'text-amber-800 dark:text-amber-300',
                    )}>{statusLabels[row.status]}</span>
                  </li>
                )
              })}
            </ul>
            {!result && <p className="text-sm text-muted-foreground">成功重装的模组沿用原启用状态。未选中或无法重装的旧 JAR 会保留并禁用。</p>}
            {result && rows.length > count && (
              <p className="text-sm text-muted-foreground">
                {rows.some(row => row.status === 'disable_failed')
                  ? '有旧文件无法禁用，请在「模组」中手动处理后再启动实例。'
                  : '需处理项目的旧 JAR 已保留并禁用，可在「模组」中手动更换文件。'}
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-3">
            <div className="flex items-center gap-2 rounded-md border bg-muted px-3 py-2 text-sm">
              <span className="text-muted-foreground">{target.previousVersion}</span>
              <ArrowRight className="size-4 text-muted-foreground" aria-hidden="true" />
              <strong>{target.mcVersion}</strong>
            </div>
            {total !== null && <p className="text-sm">此实例有 <strong>{total}</strong> 个已安装模组。</p>}
            <p className="text-sm text-muted-foreground">先检查适用于目标 Minecraft 版本和加载器的模组。检查过程只读。</p>
            <p className="text-sm text-muted-foreground">暂不重装会保留现有模组及启用状态，启动前请检查兼容性。</p>
          </div>
        )}

        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-300">{error}</p>}

        <DialogFooter className="gap-2">
          {!busy && (
            jobId ? <Button onClick={() => void install(false)}>继续查看进度</Button>
              : result ? <>
                {(result.some(needsRetry) || error) && (
                  <Button variant="outline" onClick={() => void (error ? check() : install(true))}>
                    {error ? '重新检查兼容性' : '重试失败项'}
                  </Button>
                )}
                <Button onClick={onClose}>完成</Button>
              </>
                : <>
                  <Button variant="outline" onClick={onClose}>暂不重装</Button>
                  {plan && !error
                    ? <Button onClick={() => void install(false)}>
                      {selected.size ? `重装选中的 ${selected.size} 个` : '保留并禁用旧模组'}
                    </Button>
                    : <Button onClick={() => void check()}>{error ? '重新检查兼容性' : '检查可用版本'}</Button>}
                </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
