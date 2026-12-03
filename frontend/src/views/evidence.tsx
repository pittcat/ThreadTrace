import React from 'react'

/** 证据引用链接化：LLM 在痛点/方案/嵌入式意义中以 <message-id> 标注证据来源。
 *  裸 id 对用户不可点、无意义——此处把可解析的引用渲染为编号链接 [n]，
 *  编号与该线程消息的时间序一致（story 详情页「原文溯源」同序，可交叉对照）。
 *  无 URL 映射的引用保持原文（诚实降级，不假装有链接）。
 */
const CITATION_RE = /(<[^\s<>]+@[^\s<>]+>)/g

export function linkifyEvidence(
  text: string,
  evidenceUrls: Record<string, string> | undefined | null,
  keyPrefix = 'ev',
): React.ReactNode {
  if (!text) return text
  const urls = evidenceUrls || {}
  const order = Object.keys(urls)
  const parts = text.split(CITATION_RE)
  if (parts.length === 1) return text
  return parts.map((part, i) => {
    const m = part.match(/^<([^\s<>]+@[^\s<>]+)>$/)
    if (!m) return <React.Fragment key={`${keyPrefix}-${i}`}>{part}</React.Fragment>
    const url = urls[m[1]]
    if (!url) return <React.Fragment key={`${keyPrefix}-${i}`}>{part}</React.Fragment>
    const n = order.indexOf(m[1]) + 1
    return (
      <a key={`${keyPrefix}-${i}`} href={url} target="_blank" rel="noreferrer"
         className="evidence-ref" title={`原文证据：${m[1]}`}>
        [{n || '⁉'}]
      </a>
    )
  })
}

/** 从 story 详情页 messages 数组构造 id→url 映射（保持时间序） */
export function evidenceMapFromMessages(messages: any[]): Record<string, string> {
  const out: Record<string, string> = {}
  for (const m of messages || []) {
    if (m.message_id && m.source_url) out[m.message_id] = m.source_url
  }
  return out
}
