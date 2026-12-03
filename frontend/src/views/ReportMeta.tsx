/** 报告时间信息条：覆盖窗口 / 生成时间 / 更新机制——三报共用。
 *  事实数据取自报告元信息（window/generated_at/generated），更新机制为静态契约文案。
 */
export function fmtUtcWindow(win: any): string {
  if (!win?.start || !win?.end) return ''
  const fmt = (iso: string) => iso.replace('T', ' ').replace('+00:00', '').slice(0, 16)
  return `${fmt(win.start)} → ${fmt(win.end)} UTC`
}

export function fmtGeneratedAt(iso: string): string {
  if (!iso) return ''
  // 后端时间戳统一 UTC；带时区标记的直接解析，裸 UTC 时间补 Z
  const t = new Date(/Z|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : iso + 'Z')
  if (Number.isNaN(t.getTime())) return iso
  const mm = `${t.getMonth() + 1}/${t.getDate()}`
  const hm = `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`
  return `${mm} ${hm}`
}

export default function ReportMeta({ report, cadence }: { report: any; cadence: string }) {
  const win = report?.window
  const live = report?.generated === 'live'
  return (
    <div className="card dim" style={{ fontSize: 13, marginBottom: 10 }} data-testid="report-meta">
      <div>
        <strong>时间单位</strong>：{cadence}
      </div>
      {win && (
        <div>
          <strong>覆盖窗口</strong>：{fmtUtcWindow(win)}（半开区间，不含右端）
        </div>
      )}
      {report && (
        <div>
          <strong>报告状态</strong>：{live
            ? '实时组装——每次打开即时反映最新采集与分析，未持久化快照'
            : `生成于 ${fmtGeneratedAt(report.generated_at || '')}（本地时间）`}
        </div>
      )}
    </div>
  )
}
