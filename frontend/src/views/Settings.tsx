import { useEffect, useState } from 'react'
import { api, SourceInfo, KeyStatus } from '../api'

export default function SettingsView() {
  const [sources, setSources] = useState<SourceInfo[]>([])
  const [key, setKey] = useState<KeyStatus | null>(null)
  const [keyInput, setKeyInput] = useState('')
  const [modelInput, setModelInput] = useState('')
  const [baseInput, setBaseInput] = useState('')
  const [feedback, setFeedback] = useState('')
  const [err, setErr] = useState('')
  const [weights, setWeights] = useState<Record<string, any>>({})
  const [wl, setWl] = useState<string[]>([])
  const [wlInput, setWlInput] = useState('')
  const [collecting, setCollecting] = useState('')
  const [mockInfo, setMockInfo] = useState<any>(null)
  const [repairJob, setRepairJob] = useState<any>(null)
  const [repairLimit, setRepairLimit] = useState(20)
  const [sched, setSched] = useState<any>(null)

  const reload = () => {
    api.sources().then((d) => setSources(d.sources))
    api.keyStatus().then((k) => {
      setKey(k)
      setModelInput((prev) => prev || k.model || '')
      setBaseInput((prev) => prev || k.base_url || '')
    })
    api.weights().then(setWeights)
    api.whitelist().then((d) => setWl(d.entries))
    api.mockContamination().then(setMockInfo).catch(() => setMockInfo(null))
    api.collectSchedule().then(setSched).catch(() => setSched(null))
  }
  useEffect(() => { reload() }, [])

  useEffect(() => {
    if (!repairJob?.job_id || (repairJob.status !== 'queued' && repairJob.status !== 'running')) return
    const timer = window.setInterval(async () => {
      try {
        const next = await api.reanalyzeJob(repairJob.job_id)
        setRepairJob(next)
        if (next.status !== 'queued' && next.status !== 'running') {
          api.mockContamination().then(setMockInfo).catch(() => undefined)
        }
      } catch {
        setRepairJob(null)
      }
    }, 2000)
    return () => window.clearInterval(timer)
  }, [repairJob?.job_id, repairJob?.status])

  const startRepair = async () => {
    setErr('')
    const ok = window.confirm(
      `将使用当前真实模型重跑最多 ${repairLimit} 条 mock 故事。` +
      '这会消耗模型 tokens，且大批量可能需要较长时间。确认继续？'
    )
    if (!ok) return
    try {
      setRepairJob(await api.reanalyzeMock(repairLimit))
      setFeedback('真实重跑任务已启动；完成后当前日报/周报/月报会自动重生成')
    } catch (e) { setErr(String(e)) }
  }

  const saveKey = async () => {
    setErr(''); setFeedback('')
    if (keyInput.trim().length < 8) { setErr('密钥格式不正确：长度至少 8 位'); return }
    try {
      const r = await api.saveKey(keyInput.trim(), baseInput.trim(), modelInput.trim())
      const v = r.verification
      setFeedback(v?.verified === true ? '密钥已保存，联通性验证通过'
        : v?.skipped ? '密钥已保存（跳过联通性验证）'
        : `密钥已保存，但联通性验证未通过：${v?.error_class || '未知'}（已按类归因，不回显细节）`)
      setKeyInput('')
      reload()
    } catch (e) { setErr(String(e)) }
  }

  const collect = async (subsourceKey: string) => {
    setCollecting(subsourceKey); setFeedback('')
    try {
      const stats = await api.collect(subsourceKey)
      setFeedback(`${subsourceKey} 采集完成：新增 ${stats.created}，重复 ${stats.duplicates}`)
    } catch (e) { setFeedback(`采集失败：${e}`) }
    setCollecting('')
  }

  const linux = sources.filter((s) => s.community === 'linux')
  const llvm = sources.filter((s) => s.community === 'llvm')

  return (
    <div>
      <h2>源与权重设置</h2>

      <div className="section-title">模型密钥</div>
      <div className="card">
        {key && (
          <p className="dim">
            当前状态：{key.configured
              ? <>已配置（来源：{key.source === 'ui' ? `界面配置 ${key.key_hint}` : '环境变量'}）</>
              : '未配置 —— 分析功能不可用'}
          </p>
        )}
        <label htmlFor="key-input">API Key</label>
        <input id="key-input" type="password" value={keyInput} onChange={(e) => setKeyInput(e.target.value)}
               placeholder="输入新密钥（保存后加密入库，覆盖环境变量）" />
        <label htmlFor="base-input">Base URL（Anthropic 兼容端点）</label>
        <input id="base-input" type="text" value={baseInput} onChange={(e) => setBaseInput(e.target.value)}
               placeholder="https://api.minimaxi.com/anthropic" />
        <label htmlFor="model-input">模型名</label>
        <input id="model-input" type="text" value={modelInput} onChange={(e) => setModelInput(e.target.value)}
               placeholder="MiniMax-M2" />
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn" onClick={saveKey}>保存密钥</button>
          {key?.source === 'ui' && (
            <button className="btn ghost" onClick={() => api.deleteKey().then(reload)}>清除界面密钥</button>
          )}
        </div>
        {err && <p className="error-text" role="alert">{err}</p>}
        {feedback && <p className="ok-text">{feedback}</p>}
      </div>

      {mockInfo?.count > 0 && (
        <>
          <div className="section-title">mock 分析产物清理</div>
          <div className="card">
            <p className="dim" style={{ fontSize: 13 }}>
              检测到 {mockInfo.count} 条故事仍由离线 mock 客户端派生（完成 {mockInfo.completed_count}，
              失败 {mockInfo.failed_count}）。这些内容已从正式报告隔离；只有用真实模型重跑成功后才会恢复展示。
            </p>
            <label htmlFor="repair-limit">本次重跑数量（按最近活跃优先，上限 500）</label>
            <input id="repair-limit" type="number" min={1} max={500} value={repairLimit}
                   onChange={(e) => setRepairLimit(Math.max(1, Math.min(500, Number(e.target.value) || 1)))} />
            <div className="row" style={{ marginTop: 10 }}>
              <button className="btn small" onClick={startRepair}
                      disabled={!key?.configured || repairJob?.status === 'queued' || repairJob?.status === 'running'}>
                {repairJob?.status === 'queued' || repairJob?.status === 'running' ? '真实重跑中…' : '确认并用真实模型重跑'}
              </button>
              {!key?.configured && <span className="error-text">先配置真实模型密钥</span>}
            </div>
            {repairJob && (
              <p className="dim" style={{ fontSize: 13, marginTop: 8 }}>
                任务 {repairJob.status}：{repairJob.completed}/{repairJob.total}，
                成功 {repairJob.succeeded ?? 0}，失败 {repairJob.failed ?? 0}
                {repairJob.error ? `；错误：${repairJob.error}` : ''}
              </p>
            )}
          </div>
        </>
      )}

      <div className="section-title">Linux 内核子系统</div>
      {sched && (
        <div className="card dim" style={{ fontSize: 13, marginBottom: 8 }} data-testid="collect-schedule">
          定时采集：每 {sched.interval_hours} 小时自动采集全部启用源（{sched.interval_minutes} 分钟一档）；
          上方「采集」按钮为手动即时触发。最近采集时间显示在各源行内。
        </div>
      )}
      <div className="card">
        {linux.map((s) => (
          <div className="switch-row" key={s.subsource_key}>
            <span>{s.display_name} <span className="dim mono">{s.subsource_key}</span>
              <span className="dim" style={{ fontSize: 12, marginLeft: 8 }} data-testid={`last-collect-${s.subsource_key}`}>
                {(() => {
                  const info = sched?.sources?.find((x: any) => x.subsource_key === s.subsource_key)
                  if (!s.enabled) return ''
                  if (!info || !info.last_started_at) return '· 尚未采集'
                  const t = new Date(info.last_started_at + 'Z')
                  const hm = `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`
                  const md = `${t.getMonth() + 1}/${t.getDate()}`
                  const st = info.last_status === 'completed' ? `新增 ${info.last_created}` : (info.last_status || '失败')
                  return `· 最近采集 ${md} ${hm}（${st}）`
                })()}
              </span>
            </span>
            <span className="row">
              {s.enabled && (
                <button className="btn small ghost" disabled={collecting === s.subsource_key}
                        onClick={() => collect(s.subsource_key)}>
                  {collecting === s.subsource_key ? <span className="spinner" /> : null}采集
                </button>
              )}
              <input type="checkbox" checked={s.enabled}
                     onChange={(e) => api.toggleSource(s.subsource_key, e.target.checked).then(reload)}
                     aria-label={`启用 ${s.display_name}`} />
            </span>
          </div>
        ))}
      </div>

      <div className="section-title">LLVM 社区（Discourse，WP-12 接入中）</div>
      <div className="card">
        {llvm.map((s) => (
          <div className="switch-row" key={s.subsource_key}>
            <span>{s.display_name}</span>
            <input type="checkbox" checked={s.enabled}
                   onChange={(e) => api.toggleSource(s.subsource_key, e.target.checked).then(reload)}
                   aria-label={`启用 ${s.display_name}`} />
          </div>
        ))}
      </div>

      <div className="section-title">权重偏好（保存即时生效——排序立即重算）</div>
      <div className="card">
        <p className="dim" style={{ fontSize: 13 }}>兴趣方向权重 0-10：决定「嵌入式相关性」排序分</p>
        {Object.entries(weights.interest_tags || {}).map(([tag, w]) => (
          <div key={tag} style={{ marginBottom: 6 }}>
            <label className="mono" style={{ fontSize: 13 }}>{tag}：{w as number}</label>
            <input type="range" min={0} max={10} step={1} value={w as number}
                   style={{ width: '100%' }}
                   onChange={(e) => setWeights({
                     ...weights,
                     interest_tags: { ...weights.interest_tags, [tag]: Number(e.target.value) },
                   })} />
          </div>
        ))}
        <label>降噪阈值：{(weights.noise_threshold ?? 0.5).toFixed(2)}（低于此分被过滤）</label>
        <input type="range" min={0} max={1} step={0.05} value={weights.noise_threshold ?? 0.5}
               style={{ width: '100%' }}
               onChange={(e) => setWeights({ ...weights, noise_threshold: Number(e.target.value) })} />
        <div className="row" style={{ marginTop: 10 }}>
          <span style={{ fontSize: 13 }}>日报输出粒度：</span>
          {(['light', 'standard'] as const).map((d) => (
            <button key={d} className={`btn small ${(weights.output_detail ?? 'standard') === d ? '' : 'ghost'}`}
                    onClick={() => setWeights({ ...weights, output_detail: d })}>
              {d === 'light' ? '轻量（只读精选）' : '标准'}
            </button>
          ))}
        </div>
        <p className="dim" style={{ fontSize: 12, marginTop: 8 }}>
          report_focus / depth 已存储但本期不生效（I-05，后续版本接入）
        </p>
        <button className="btn small" style={{ marginTop: 10 }}
                onClick={() => api.saveWeights(weights).then(() => setFeedback('权重已保存并即时重算排序'))}>
          保存权重
        </button>
      </div>

      <div className="section-title">子系统白名单</div>
      <div className="card">
        <div className="row">
          <input type="text" style={{ flex: 1 }} value={wlInput} onChange={(e) => setWlInput(e.target.value)}
                 placeholder="如 linux-arm / bpf" />
          <button className="btn small" onClick={() => {
            if (!wlInput.trim()) return
            api.addWhitelist(wlInput.trim()).then(() => { setWlInput(''); reload() })
          }}>添加</button>
        </div>
        {wl.length === 0 && <p className="dim" style={{ marginTop: 10 }}>白名单为空 —— 命中的线程会获得提升</p>}
        {wl.map((e) => (
          <p key={e} style={{ margin: '6px 0' }}>
            <span className="tag">{e}</span>
            <button className="btn small ghost" onClick={() => api.delWhitelist(e).then(reload)}>移除</button>
          </p>
        ))}
      </div>
    </div>
  )
}
