import { useEffect, useState } from 'react'
import { api, Term } from '../api'

export default function TermsView() {
  const [terms, setTerms] = useState<Term[]>([])
  const [diff, setDiff] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [open, setOpen] = useState<number | null>(null)
  const [edit, setEdit] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)

  const load = () => api.terms().then((d) => setTerms(d.terms))
  useEffect(() => { load() }, [])

  const visible = terms.filter((t) => (!diff || t.difficulty === diff) && (!statusFilter || t.status === statusFilter))
  const unreviewed = terms.filter((t) => t.status === 'auto_draft').length

  const startEdit = (t: Term) => {
    setEdit({ brief: t.brief, linux_view: t.linux_view, llvm_view: t.llvm_view, embedded_view: t.embedded_view, difficulty: t.difficulty })
    setOpen(t.id)
  }

  const saveReview = async (t: Term) => {
    setBusy(true)
    try { await api.reviewTerm(t.id, edit); await load() } catch (e) { alert(String(e)) }
    setBusy(false)
  }

  const expand = async (t: Term) => {
    setBusy(true)
    try {
      const r: any = await api.expandTerm(t.id)
      if (!r.ok) alert(`补全失败：${r.reason}`)
      await load()
    } catch (e) { alert(String(e)) }
    setBusy(false)
  }

  return (
    <div>
      <h2>术语库 {unreviewed > 0 && <span className="tag status-pending">{unreviewed} 个待复核</span>}</h2>
      <div className="row" style={{ marginBottom: 12 }}>
        {['', 'easy', 'medium', 'hard'].map((d) => (
          <button key={d} className={`btn small ${diff === d ? '' : 'ghost'}`} onClick={() => setDiff(d)}>
            {d === '' ? '全部难度' : d === 'easy' ? '入门' : d === 'medium' ? '进阶' : '深入'}
          </button>
        ))}
        <span style={{ width: 12 }} />
        {[['', '全部状态'], ['auto_draft', '待复核'], ['reviewed', '已复核']].map(([v, label]) => (
          <button key={v} className={`btn small ${statusFilter === v ? '' : 'ghost'}`} onClick={() => setStatusFilter(v)}>{label}</button>
        ))}
      </div>
      {visible.length === 0 && <div className="card dim">暂无术语 —— 术语随故事分析自动沉淀。</div>}
      {visible.map((t) => (
        <div className="card" key={t.id}>
          <div className="row" style={{ justifyContent: 'space-between' }}>
            <strong className="mono" style={{ cursor: 'pointer' }}
                    onClick={() => { setOpen(open === t.id ? null : t.id); if (open !== t.id) startEdit(t) }}>
              {t.term}
            </strong>
            <span className="row">
              <span className="tag">{t.difficulty}</span>
              {t.status === 'reviewed'
                ? <span className="tag" style={{ color: 'var(--green, #4a4)' }}>已复核</span>
                : <span className="tag status-pending">待复核</span>}
            </span>
          </div>
          <p style={{ margin: '6px 0' }}>{t.brief}</p>
          {open === t.id && (
            <div style={{ borderTop: '1px dashed var(--line)', marginTop: 10, paddingTop: 10 }}>
              {t.status === 'auto_draft' ? (
                <div>
                  {(['brief', 'linux_view', 'llvm_view', 'embedded_view'] as const).map((f) => (
                    <div key={f} style={{ marginBottom: 8 }}>
                      <label className="dim" style={{ fontSize: 12 }}>
                        {f === 'brief' ? '一句话解释' : f === 'linux_view' ? 'Linux 视角' : f === 'llvm_view' ? 'LLVM 视角' : '嵌入式视角'}
                      </label>
                      <textarea rows={2} style={{ width: '100%' }} value={edit[f] || ''}
                                onChange={(e) => setEdit({ ...edit, [f]: e.target.value })} />
                    </div>
                  ))}
                  <div className="row">
                    {['easy', 'medium', 'hard'].map((d) => (
                      <button key={d} className={`btn small ${edit.difficulty === d ? '' : 'ghost'}`}
                              onClick={() => setEdit({ ...edit, difficulty: d })}>
                        {d === 'easy' ? '入门' : d === 'medium' ? '进阶' : '深入'}
                      </button>
                    ))}
                  </div>
                  <div className="row" style={{ marginTop: 8 }}>
                    <button className="btn small" disabled={busy} onClick={() => saveReview(t)}>
                      {busy ? '…' : '确认复核'}
                    </button>
                    <button className="btn small ghost" disabled={busy} onClick={() => expand(t)}
                            title="LLM 补全空缺的三层对照段">
                      LLM 补全对照
                    </button>
                  </div>
                </div>
              ) : (
                <div>
                  <p><span className="tag">Linux 视角</span>{t.linux_view || '待补充'}</p>
                  <p><span className="tag">LLVM 视角</span>{t.llvm_view || '待补充'}</p>
                  <p><span className="tag">嵌入式视角</span>{t.embedded_view || '待补充'}</p>
                </div>
              )}
              <p className="dim" style={{ fontSize: 12 }}>出现 {t.occurrence_count} 次</p>
            </div>
          )}
        </div>
      ))}
    </div>
  )
}
