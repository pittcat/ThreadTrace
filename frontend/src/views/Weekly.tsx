import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { trendTag } from './Daily'
import ReportMeta from './ReportMeta'
import { linkifyEvidence } from './evidence'

export function isoWeekKey(d = new Date()) {
  const date = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()))
  const dayNum = (date.getUTCDay() + 6) % 7
  date.setUTCDate(date.getUTCDate() - dayNum + 3)
  const firstThursday = new Date(Date.UTC(date.getUTCFullYear(), 0, 4))
  const week = 1 + Math.round(((date.getTime() - firstThursday.getTime()) / 86400000 - 3 + ((firstThursday.getUTCDay() + 6) % 7)) / 7)
  return `${date.getUTCFullYear()}-W${String(week).padStart(2, '0')}`
}

export default function WeeklyView() {
  const [report, setReport] = useState<any>(null)
  const [error, setError] = useState('')
  const [generating, setGenerating] = useState(false)
  const week = isoWeekKey()

  useEffect(() => { api.weekly(week).then(setReport).catch((e) => setError(String(e))) }, [week])

  const generate = async () => {
    setGenerating(true)
    try { setReport(await api.generateWeekly(week)); setError('') } catch (e) { setError(String(e)) }
    setGenerating(false)
  }

  const ta = report?.trend_analysis
  const ov = report?.overview

  return (
    <div>
      <h2>周报 <span className="dim mono">{week}</span>
        <button className="btn small ghost" style={{ marginLeft: 12 }} onClick={generate} disabled={generating}>
          {generating ? '生成中…' : '生成/重新生成'}
        </button>
      </h2>
      <ReportMeta report={report}
                  cadence="按 ISO 周为单位（周一至周日 UTC，周报窗口）· 手动触发生成——不自动更新，生成时间见下方" />
      {error && !report && <div className="card dim">{error.includes('404') ? '本周报告尚未生成——点击上方按钮生成。周报不自动更新，生成后即为本期快照。' : error}</div>}

      {ov && (
        <div className="card">
          <h3>社区概览</h3>
          <div className="row" style={{ alignItems: 'flex-start' }}>
            {(['linux', 'llvm'] as const).map((c) => (
              <div key={c} style={{ flex: 1 }}>
                <span className="tag">{c === 'linux' ? 'Linux 内核' : 'LLVM'}</span>
                <p style={{ fontSize: 13 }}>{ov[c]?.thread_count ?? 0} 个活跃线程</p>
                {(ov[c]?.hot_directions || []).map((d: any) => (
                  <span key={d.tag} className="tag" style={{ marginRight: 4 }}>{d.tag} ×{d.threads}</span>
                ))}
              </div>
            ))}
          </div>
          {(ov.cross_notes || []).map((n: string, i: number) => (
            <p key={i} className="dim" style={{ fontSize: 13, margin: '4px 0' }}>⇄ {n}</p>
          ))}
        </div>
      )}

      {report?.deep_stories?.length > 0 && (
        <div className="card">
          <h3>重点技术故事（本周精读）</h3>
          {(report.deep_stories as any[]).map((s) => (
            <div key={s.thread_id} style={{ marginBottom: 10 }}>
              <Link to={`/story/${s.story_id}`}><strong>{s.title}</strong></Link> {trendTag(s.trend_class)}
              <p style={{ margin: '4px 0', fontSize: 13 }}><span className="tag">痛点</span>{s.pain_point}</p>
              <p style={{ margin: '4px 0', fontSize: 13 }}><span className="tag">方案</span>{s.solution}</p>
              <p className="dim" style={{ margin: '4px 0', fontSize: 13 }}>{linkifyEvidence(s.embedded_significance, (s as any).evidence_urls, `w${s.story_id}`)}</p>
            </div>
          ))}
        </div>
      )}

      {ta && (
        <div className="card">
          <h3>趋势三分（确定性分类，理由必录）</h3>
          {(['landing', 'exploring', 'noisy'] as const).map((cls) => {
            const g = ta[cls]
            if (!g) return null
            return (
              <div key={cls} style={{ marginBottom: 12 }}>
                <strong>{trendTag(cls)} {(g.threads || []).length} 个线程</strong>
                <p className="dim" style={{ fontSize: 12, margin: '2px 0' }}>{g.guidance}</p>
                {(g.threads || []).map((item: any) => (
                  <p key={item.thread_id} style={{ margin: '4px 0', fontSize: 13 }}>
                    {item.story_id ? <Link to={`/story/${item.story_id}`}>{item.subject || item.title}</Link> : (item.subject || item.title)}
                    {item.reason && <span className="dim"> — {item.reason}</span>}
                  </p>
                ))}
                {(g.takeaways || []).map((tk: any, i: number) => (
                  <p key={i} style={{ fontSize: 13, margin: '4px 0' }}>
                    ★ {tk.excerpt}
                    {tk.evidence_ids?.length > 0 && <span className="dim">（证据 {tk.evidence_ids.length} 条）</span>}
                  </p>
                ))}
              </div>
            )
          })}
        </div>
      )}

      {report?.tracking_pool?.length > 0 && (
        <div className="card">
          <h3>长线跟踪池</h3>
          {(report.tracking_pool as any[]).map((t) => (
            <div key={t.thread_id} style={{ marginBottom: 8, fontSize: 13 }}>
              📌 {t.story_id ? <Link to={`/story/${t.story_id}`}>{t.title}</Link> : <strong>{t.title}</strong>}
              <span className="tag" style={{ marginLeft: 6 }}>{t.current_stage || '未知阶段'}</span>
              {!t.active_this_week && <span className="tag">本周无新动态</span>}
              {t.note && <p className="dim" style={{ margin: '2px 0' }}>备注：{t.note}</p>}
              {(t.lifecycle || []).length > 0 && (
                <p className="dim" style={{ margin: '2px 0' }}>
                  弧线：{(t.lifecycle as any[]).map((l) => l.stage || l).join(' → ')}
                  {t.timeline_reconstruction && <em>（{t.timeline_reconstruction}）</em>}
                </p>
              )}
            </div>
          ))}
        </div>
      )}

      {report?.terms && (report.terms.new?.length > 0 || report.terms.updated?.length > 0) && (
        <div className="card" style={{ fontSize: 13 }}>
          <h3>术语变化</h3>
          {(report.terms.new || []).length > 0 && (
            <p>新增：{(report.terms.new as any[]).map((t) => <span key={t.term} className="tag" style={{ marginRight: 4 }} title={t.brief}>{t.term}</span>)}</p>
          )}
          {(report.terms.updated || []).length > 0 && (
            <p>复现：{(report.terms.updated as any[]).map((t) => <span key={t.term} className="tag" style={{ marginRight: 4 }}>{t.term}×{t.occurrence_count}</span>)}</p>
          )}
        </div>
      )}
    </div>
  )
}
