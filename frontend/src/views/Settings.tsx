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

  const reload = () => {
    api.sources().then((d) => setSources(d.sources))
    api.keyStatus().then((k) => {
      setKey(k)
      setModelInput((prev) => prev || k.model || '')
      setBaseInput((prev) => prev || k.base_url || '')
    })
    api.weights().then(setWeights)
    api.whitelist().then((d) => setWl(d.entries))
  }
  useEffect(() => { reload() }, [])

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

      <div className="section-title">Linux 内核子系统</div>
      <div className="card">
        {linux.map((s) => (
          <div className="switch-row" key={s.subsource_key}>
            <span>{s.display_name} <span className="dim mono">{s.subsource_key}</span></span>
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
