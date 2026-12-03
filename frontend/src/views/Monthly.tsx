import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { trendTag } from './Daily'
import ReportMeta from './ReportMeta'
import { linkifyEvidence } from './evidence'

function monthKey(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function SeqBar({ seq }: { seq: any[] }) {
  const color: Record<string, string> = { landing: 'var(--green, #4a4)', exploring: 'var(--amber, #ca3)', noisy: 'var(--red, #c55)' }
  return (
    <span className="row" style={{ gap: 2, display: 'inline-flex' }}>
      {seq.map((s, i) => (
        <span key={i} title={`${s.at.slice(0, 10)}: ${s.trend}`}
              style={{ width: 14, height: 10, borderRadius: 2, display: 'inline-block',
                       background: color[s.trend] || '#888' }} />
      ))}
    </span>
  )
}

export default function MonthlyView() {
  const [report, setReport] = useState<any>(null)
  const [error, setError] = useState('')
  const [generating, setGenerating] = useState(false)
  const month = monthKey()

  useEffect(() => { api.monthly(month).then(setReport).catch((e) => setError(String(e))) }, [month])

  const generate = async () => {
    setGenerating(true)
    try { setReport(await api.generateMonthly(month)); setError('') } catch (e) { setError(String(e)) }
    setGenerating(false)
  }

  const mm = report?.migration_matrix
  const num = report?.numbers

  return (
    <div>
      <h2>月报 <span className="dim mono">{month}</span>
        <button className="btn small ghost" style={{ marginLeft: 12 }} onClick={generate} disabled={generating}>
          {generating ? '生成中…' : '生成/重新生成'}
        </button>
      </h2>
      <p className="dim" style={{ fontSize: 13 }}>
        月报回答的是二阶问题：正在发生的事情正在怎样变化。迁移矩阵为按周重放的重建值（非当时实见）。
      </p>
      <ReportMeta report={report}
                  cadence="按 UTC 自然月为单位 · 手动触发生成——不自动更新，生成时间见下方；迁移矩阵为按周重放的重建值" />
      {error && !report && <div className="card dim">{error.includes('404') ? '本月报告尚未生成——点击上方按钮生成。月报不自动更新，生成后即为本期快照。' : error}</div>}

      {num && (
        <div className="card" style={{ fontSize: 13 }}>
          <h3>月度数字</h3>
          <p>
            {num.threads_active} 活跃线程 · {num.messages_collected} 封消息 ·
            分析成功率 {num.analysis_success_rate}%（{num.stories_completed}成/{num.stories_failed}败）·
            降噪过滤 {num.noise_filtered}（{num.noise_ratio}%）·
            新术语 {num.terms_new}（累计已复核 {num.terms_reviewed_total}）· 钉住 {num.pins_total}
          </p>
        </div>
      )}

      {report?.selection?.length > 0 && (
        <div className="card">
          <h3>月度精选 —— 只读这些就读这些</h3>
          {(report.selection as any[]).map((s, i) => (
            <p key={s.thread_id} style={{ margin: '6px 0' }}>
              <span className="dim mono">{String(i + 1).padStart(2, '0')}.</span>{' '}
              {s.story_id ? <Link to={`/story/${s.story_id}`}><strong>{s.title}</strong></Link> : <strong>{s.title}</strong>}
              {' '}{trendTag(s.trend_class)}
              <br /><span className="dim" style={{ fontSize: 13 }}>{linkifyEvidence(s.embedded_significance, (s as any).evidence_urls, `m${s.story_id}`)}</span>
            </p>
          ))}
        </div>
      )}

      {mm && (
        <div className="card">
          <h3>趋势迁移矩阵 <span className="dim" style={{ fontSize: 12 }}>重建值 · 绿=落地 黄=探索 红=热闹落地弱</span></h3>
          {mm.graduated?.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <strong>🎓 本月毕业（探索 → 落地且保持）</strong>
              {mm.graduated.map((g: any) => (
                <p key={g.thread_id} style={{ margin: '4px 0', fontSize: 13 }}>
                  <SeqBar seq={g.sequence} /> {g.subject}
                </p>
              ))}
            </div>
          )}
          {mm.cooled?.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <strong>🧊 本月退烧（落地/探索 → 热闹落地弱）</strong>
              {mm.cooled.map((g: any) => (
                <p key={g.thread_id} style={{ margin: '4px 0', fontSize: 13 }}>
                  <SeqBar seq={g.sequence} /> {g.subject}
                </p>
              ))}
            </div>
          )}
          {mm.oscillating?.length > 0 && (
            <div style={{ marginBottom: 10 }}>
              <strong>🌀 反复振荡（迁移 ≥2 次——证据混杂，高价值信号）</strong>
              {mm.oscillating.map((g: any) => (
                <p key={g.thread_id} style={{ margin: '4px 0', fontSize: 13 }}>
                  <SeqBar seq={g.sequence} /> {g.subject}
                  <span className="dim">（{g.transitions.length} 次迁移）</span>
                </p>
              ))}
            </div>
          )}
          {mm.graduated?.length === 0 && mm.cooled?.length === 0 && mm.oscillating?.length === 0 && (
            <p className="dim">本月无显著迁移事件。</p>
          )}
          {Object.keys(mm.transition_counts || {}).length > 0 && (
            <p className="dim" style={{ fontSize: 12 }}>
              迁移统计：{Object.entries(mm.transition_counts).map(([k, v]) => `${k}×${v}`).join(' · ')}
            </p>
          )}
        </div>
      )}

      {report?.landing_rhythm?.by_week?.length > 0 && (
        <div className="card" style={{ fontSize: 13 }}>
          <h3>落地聚类节奏</h3>
          <div className="row" style={{ alignItems: 'flex-end', gap: 8 }}>
            {report.landing_rhythm.by_week.map((w: any) => (
              <div key={w.week} style={{ textAlign: 'center' }}>
                <div style={{ width: 28, background: 'var(--green, #4a4)', borderRadius: 3,
                              height: Math.max(4, w.first_landing_threads * 14), margin: '0 auto' }} />
                <span className="dim" style={{ fontSize: 11 }}>{w.week.slice(5)}</span>
                <br /><span style={{ fontSize: 12 }}>{w.first_landing_threads}</span>
              </div>
            ))}
          </div>
          <p className="dim" style={{ fontSize: 12 }}>{report.landing_rhythm.note}</p>
        </div>
      )}

      {report?.tracking_arcs?.length > 0 && (
        <div className="card">
          <h3>长线跟踪月度弧线</h3>
          {(report.tracking_arcs as any[]).map((t) => (
            <div key={t.thread_id} style={{ marginBottom: 8, fontSize: 13 }}>
              📌 {t.story_id ? <Link to={`/story/${t.story_id}`}>{t.title}</Link> : <strong>{t.title}</strong>}
              <span className="tag" style={{ marginLeft: 6 }}>{t.current_stage || '未知'}</span>
              {t.month_arc?.versions_seen?.length > 0 && (
                <span className="dim"> v{t.month_arc.versions_seen.join('→v')}</span>
              )}
              {t.month_arc?.trend_sequence?.length > 0 && (
                <span style={{ marginLeft: 6 }}><SeqBar seq={t.month_arc.trend_sequence} /></span>
              )}
              {t.month_arc?.reconstruction_note && (
                <p className="dim" style={{ margin: '2px 0' }}><em>{t.month_arc.reconstruction_note}</em></p>
              )}
            </div>
          ))}
        </div>
      )}

      {report?.noise_retrospective?.length > 0 && (
        <div className="card">
          <h3>降噪复盘 —— 系统自我校准</h3>
          <p className="dim" style={{ fontSize: 12 }}>
            月初被过滤、月内却显重要迹象的线程。wrong_at_filter_time = 过滤时证据已存在（规则需修）；
            evidence_evolved = 证据事后出现（原决定或正确）。
          </p>
          {(report.noise_retrospective as any[]).map((r) => (
            <p key={r.thread_id} style={{ margin: '4px 0', fontSize: 13 }}>
              <span className="tag">{r.rule_name}</span>{' '}
              <span className={`tag ${r.classification === 'wrong_at_filter_time' ? 'status-failed' : ''}`}>
                {r.classification === 'wrong_at_filter_time' ? '过滤时即错' : '事后证据变化'}
              </span>{' '}
              {r.subject}
              <span className="dim">（{r.evidence.length} 条证据，月内 {r.message_growth} 封）</span>
            </p>
          ))}
        </div>
      )}

      {report?.term_maturation?.maturing?.length > 0 && (
        <div className="card" style={{ fontSize: 13 }}>
          <h3>术语成熟轨迹</h3>
          {(report.term_maturation.maturing as any[]).map((t) => (
            <p key={t.term} style={{ margin: '4px 0' }}>
              <strong className="mono">{t.term}</strong>
              <span className="tag" style={{ marginLeft: 6 }}>×{t.occurrence_count}</span>
              <span className="dim"> — {t.brief}</span>
            </p>
          ))}
          <p className="dim" style={{ fontSize: 12 }}>{report.term_maturation.note}</p>
        </div>
      )}

      {report?.watchlist?.length > 0 && (
        <div className="card">
          <h3>下月观察清单</h3>
          {(report.watchlist as any[]).map((w) => (
            <div key={w.thread_id} style={{ marginBottom: 6, fontSize: 13 }}>
              <strong>{w.subject}</strong> {trendTag(w.trend_class)}
              {(w.reasons as string[]).map((r, i) => (
                <p key={i} className="dim" style={{ margin: '2px 0' }}>→ {r}</p>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
