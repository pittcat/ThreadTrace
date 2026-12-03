import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, StoryCard } from '../api'
import ReportMeta from './ReportMeta'
import { linkifyEvidence } from './evidence'

export function trendTag(cls: string) {
  if (cls === 'landing') return <span className="tag trend-strong">落地</span>
  if (cls === 'noisy') return <span className="tag trend-hot">热闹但落地弱</span>
  if (cls === 'exploring') return <span className="tag trend-explore">探索中</span>
  return null
}

export default function DailyView() {
  const [report, setReport] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState<'all' | 'linux' | 'llvm'>('all')
  const [showNoise, setShowNoise] = useState(false)
  const [generating, setGenerating] = useState(false)
  const today = new Date().toISOString().slice(0, 10)

  const load = () => {
    setLoading(true)
    api.daily(today)
      .then(setReport)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }
  useEffect(load, [today])

  const generate = async () => {
    setGenerating(true)
    try { setReport(await api.generateDaily(today)) } catch (e) { setError(String(e)) }
    setGenerating(false)
  }

  const stories: StoryCard[] = report?.stories ?? []
  const visible = stories.filter((s) => filter === 'all' || s.community === filter)
  const pinToggle = async (s: StoryCard) => {
    if (s.pinned) await api.removePin(s.thread_id)
    else await api.addPin(s.thread_id)
    load()
  }

  return (
    <div>
      <h2>日报扫描 <span className="dim mono">{today}</span>
        <button className="btn small ghost" style={{ marginLeft: 12 }} onClick={generate} disabled={generating}>
          {generating ? '生成中…' : '重新生成'}
        </button>
      </h2>

      <ReportMeta report={report}
                  cadence="按 UTC 自然天为单位 · 源采集每 6 小时自动进行 · 「重新生成」持久化当日快照，否则实时组装" />

      {report?.source_activity && (
        <div className="card dim" style={{ fontSize: 13 }}>
          <strong>源活跃度</strong>：
          {(report.source_activity as any[]).map((sa) => (
            <span key={sa.subsource_key} className="tag" style={{ marginRight: 6 }}>
              {sa.subsource_key} {sa.new_messages}新/{sa.active_threads}线程
            </span>
          ))}
          {report.generated === 'live' && <span className="tag">实时组装（未持久化）</span>}
        </div>
      )}

      {report?.noise_stats && (
        <div className="card" style={{ fontSize: 13 }}>
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <span>
              <strong>降噪说明</strong>：过滤 {report.filtered_out_count} 线程
              {Object.entries(report.noise_stats.by_rule || {}).map(([rule, n]) => (
                <span key={rule} className="tag" style={{ marginLeft: 6 }}>{rule} ×{n as number}</span>
              ))}
            </span>
            <button className="btn small ghost" onClick={() => setShowNoise(!showNoise)}>
              {showNoise ? '收起' : '查看被过滤项'}
            </button>
          </div>
          {showNoise && (report.noise_entries as any[]).map((n) => (
            <p key={n.thread_id} className="dim" style={{ margin: '4px 0', fontSize: 12 }}>
              <span className="tag">{n.rule_name}</span> {n.subject}
            </p>
          ))}
        </div>
      )}

      {report?.new_terms?.length > 0 && (
        <div className="card" style={{ fontSize: 13 }}>
          <strong>当日新增术语</strong>：
          {(report.new_terms as any[]).map((t) => (
            <span key={t.term} className="tag" style={{ marginRight: 6 }} title={t.brief}>{t.term}</span>
          ))}
        </div>
      )}

      <div className="row" style={{ marginBottom: 14, marginTop: 14 }}>
        {(['all', 'linux', 'llvm'] as const).map((f) => (
          <button key={f} className={`btn small ${filter === f ? '' : 'ghost'}`} onClick={() => setFilter(f)}>
            {f === 'all' ? '全部' : f === 'linux' ? 'Linux' : 'LLVM'}
          </button>
        ))}
      </div>
      {loading && <p><span className="spinner" />加载中…</p>}
      {error && <p className="error-text">加载失败：{error}</p>}
      {!loading && !error && visible.length === 0 && (
        <div className="card dim">还没有故事。到「源与权重」启用子源并配置模型密钥，然后触发采集与分析。</div>
      )}
      {visible.map((s) => (
        <div className="card" key={s.story_id}>
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <h3 style={{ margin: 0 }}>
              <Link to={`/story/${s.story_id}`}>{s.title || '(未命名线程)'}</Link>
            </h3>
            <span className="row">
              {trendTag(s.trend_class)}
              {s.status === 'failed' && <span className="tag status-failed">⚠ 分析失败</span>}
              {s.status === 'pending' && <span className="tag status-pending">待分析</span>}
              <button className="btn small ghost" title={s.pinned ? '移出长线跟踪' : '钉住到长线跟踪'}
                      onClick={() => pinToggle(s)}>
                {s.pinned ? '📌 已钉' : '钉住'}
              </button>
            </span>
          </div>
          <p className="dim" style={{ margin: '6px 0' }}>
            <span className="tag">{s.community}</span>
            {s.lifecycle_stage && <span className="tag">{s.lifecycle_stage}</span>}
            {s.message_count} 封邮件 · 嵌入式相关性 {(s.relevance_score * 100).toFixed(0)}%
          </p>
          {s.embedded_significance && <p style={{ margin: '6px 0' }}>{linkifyEvidence(s.embedded_significance, (s as any).evidence_urls, `d${s.story_id}`)}</p>}
          {s.status === 'failed' && <p className="error-text">失败原因:{s.fail_reason} — 可进入详情页重试</p>}
        </div>
      ))}
    </div>
  )
}
