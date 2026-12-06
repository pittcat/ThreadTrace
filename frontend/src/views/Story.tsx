import { useEffect, useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import { api } from '../api'
import { trendTag } from './Daily'
import { linkifyEvidence, evidenceMapFromMessages } from './evidence'

export default function StoryView() {
  const { id } = useParams()
  const [story, setStory] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [error, setError] = useState('')

  const load = () => {
    setError('')  // 路由内切换 story（/story/A → /story/B）时必须清掉旧错误态
    api.story(Number(id)).then(setStory).catch((e) => setError(String(e)))
  }
  useEffect(load, [id])

  const retry = async () => {
    setBusy(true); setMsg('')
    try {
      const r = await api.retryStory(Number(id))
      if (r.status === 'completed') { setMsg('分析完成'); load() }
      else setMsg(`仍未成功：${r.fail_reason || r.status}`)
    } catch (e) { setMsg(String(e)) }
    setBusy(false)
  }

  const pinToggle = async () => {
    if (story.pinned) await api.removePin(story.thread_id)
    else await api.addPin(story.thread_id)
    load()
  }

  if (error) return <p className="error-text">{error}</p>
  if (!story) return <p><span className="spinner" />加载中…</p>

  const positions: any[] = story.positions || []
  const lifecycle: any[] = story.lifecycle || []
  const messages: any[] = story.messages || []
  const evMap = evidenceMapFromMessages(messages)
  const links: any[] = story.series_links || []
  const needsRealReanalysis = Boolean(story.needs_real_reanalysis)

  return (
    <div>
      <p><Link to="/">← 返回日报</Link></p>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h2 style={{ margin: 0 }}>{story.title}</h2>
        <span className="row">
          {trendTag(story.trend_class)}
          {story.lifecycle_stage && <span className="tag">{story.lifecycle_stage}</span>}
          <button className="btn small ghost" onClick={pinToggle}>
            {story.pinned ? '📌 已钉住（点击移出）' : '钉住到长线跟踪'}
          </button>
        </span>
      </div>
      <p className="dim">
        <span className="tag">{story.community}</span>
        {(story.domain_tags || []).map((t: string) => <span key={t} className="tag">{t}</span>)}
        {story.message_count} 封邮件
        {story.incomplete_series && <span className="tag status-failed">⚠ 补丁系列不完整（缺封/缺 cover letter）</span>}
      </p>

      {needsRealReanalysis && (
        <div className="card">
          <p className="error-text">
            这条故事是离线 mock 演示产物，不是真实模型分析；生产页面已停止把它当作正式内容展示。
          </p>
          <p className="dim" style={{ fontSize: 13 }}>
            点击下方按钮会用当前配置的真实模型重新分析该线程；成功前不再显示 mock 的痛点/方案/嵌入式意义。
          </p>
          <button className="btn small" disabled={busy} onClick={retry}>
            {busy ? '真实重跑中…' : '用真实模型重新分析'}
          </button>
          {msg && <p className="dim">{msg}</p>}
        </div>
      )}

      {story.status === 'skipped' && (
        <div className="card">
          <p className="dim">
            该线程被降噪规则过滤，<strong>未调用模型</strong>（不是分析失败）。
            脱离降噪后会自动重新进入分析候选，也可在此手动触发。
          </p>
          <button className="btn small" disabled={busy} onClick={retry}>{busy ? '分析中…' : '手动分析（绕过降噪）'}</button>
          {msg && <p className="dim">{msg}</p>}
        </div>
      )}

      {story.status === 'failed' && !needsRealReanalysis && (
        <div className="card">
          <p className="error-text">分析失败：{story.fail_reason}</p>
          <button className="btn small" disabled={busy} onClick={retry}>{busy ? '重试中…' : '重试分析'}</button>
          {msg && <p className="dim">{msg}</p>}
        </div>
      )}

      {story.status === 'completed' && !needsRealReanalysis && (
        <>
          <div className="card">
            <h3>痛点</h3><p>{linkifyEvidence(story.pain_point, evMap, 'pain')}</p>
            <h3>方案</h3><p>{linkifyEvidence(story.solution, evMap, 'sol')}</p>
            <h3>嵌入式意义</h3><p>{linkifyEvidence(story.embedded_significance, evMap, 'sig')}</p>
          </div>

          {positions.length > 0 && (
            <div className="card">
              <h3>各方立场</h3>
              {positions.map((p, i) => (
                <p key={i} style={{ fontSize: 13 }}>
                  <strong>{p.who || p.role || p.camp}</strong>：{linkifyEvidence(p.stance || p.position || p.summary || '', evMap, `pos${i}`)}
                  {(p.message_ref || p.evidence_ids?.length) && (
                    <span className="dim">（{linkifyEvidence(p.message_ref || `${p.evidence_ids.length} 条原文证据`, evMap, `posr${i}`)}）</span>
                  )}
                </p>
              ))}
            </div>
          )}

          {lifecycle.length > 0 && (
            <div className="card">
              <h3>生命周期弧线 <span className="dim" style={{ fontSize: 12 }}>模型重建，需复核</span></h3>
              <p style={{ fontSize: 13 }}>
                {lifecycle.map((l: any, i: number) => (
                  <span key={i}>
                    <span className="tag">{l.stage || l}</span>
                    {i < lifecycle.length - 1 && ' → '}
                  </span>
                ))}
              </p>
              {lifecycle.map((l: any, i: number) => l.note && (
                <p key={i} className="dim" style={{ fontSize: 12 }}>{l.stage}：{l.note}</p>
              ))}
            </div>
          )}

          {links.length > 0 && (
            <div className="card">
              <h3>跨版本系列互链</h3>
              {links.map((l) => (
                <p key={l.thread_id} style={{ fontSize: 13 }}>
                  {l.story_id
                    ? <Link to={`/story/${l.story_id}`}>{l.subject}</Link>
                    : l.subject}
                  <span className="tag" style={{ marginLeft: 6 }}>{l.lifecycle_stage}</span>
                </p>
              ))}
            </div>
          )}
        </>
      )}

      {messages.length > 0 && (
        <div className="card">
          <h3>原文溯源（{messages.length} 封）</h3>
          {messages.map((m, i) => (
            <p key={m.message_id} style={{ fontSize: 12, margin: '4px 0' }}>
              <span className="dim mono">[{i + 1}]</span>{' '}
              <span className="dim mono">{m.sent_at.slice(0, 16).replace('T', ' ')}</span>{' '}
              <a href={m.source_url} target="_blank" rel="noreferrer">{m.subject}</a>{' '}
              <span className="dim">— {m.sender}</span>
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
