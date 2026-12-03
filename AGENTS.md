# ThreadTrace 项目操作备忘

## 验证命令
- 后端测试：`cd backend && TT_DISABLE_SCHEDULER=1 ./.venv/bin/python -m pytest tests -q`
- 前端编译：`cd frontend && node_modules/.bin/tsc --noEmit`（不要 npx tsc——会拉错包）
- 前端构建：`cd frontend && node_modules/.bin/vite build`
- CQ 评估：`backend/.venv/bin/python scripts/cq_eval.py --db <db路径>`
- 夹具录制：`python scripts/record_fixtures.py --list <list> --sample <id>`
- 迁移：`cd backend && ../backend/.venv/bin/python -m alembic upgrade head`（alembic/ 在 backend/）

## 环境陷阱（实测 2025-12）
1. **PYTHONPATH 污染**：用户 shell 导出 PYTHONPATH 指向 python3.13/3.9 系统包，
   会破坏 venv 隔离（pip 装错位置/导入错乱）。venv 内 pip 操作必须：
   `env -u PYTHONPATH ./.venv/bin/python -m pip install <pkg>`
2. **npm 网络不稳**：registry.npmjs.org 直连常 ECONNRESET。
   用 `npm install --registry=https://registry.npmmirror.com`。
   rollup 平台二进制若缺（ERR_DLOPEN_FAILED）：
   `npm install @rollup/rollup-darwin-arm64 --registry=https://registry.npmmirror.com --no-save`
   esbuild postinstall 被拦时：`npm install-scripts approve esbuild`
3. venv 在 `backend/.venv`（Python 3.12）。

## 契约要点（改动前必读 docs/plans）
- 趋势词表：landing/exploring/noisy（不是早期原型的 strong_landing/hot_weak）
- 落地证据身份规则（AR-05 硬化）：维护者表态或回复消息才算；根帖自我宣称不算
- 跨版本系列：互链线程共享信号池与最大版本数（CQ-06 实测修正）
- 替身纪律：回放替身未命中 URL/prompt 必须显式失败（防假绿）
- 维护者身份只信 config/maintainers.yaml，不信模型猜测（AR-08）
- MiniMax/M3.x Anthropic 兼容端点的 effort 契约：请求体 `thinking={"type":"adaptive"}` + `output_config.effort`；不要发送 `x-effort` 头或依赖 `budget_tokens`

## 二期源已接入（2026-12-03）
- qemu/uboot → lore.kernel.org public-inbox（复用既有适配器）
- zephyr/riscv-eco → groups.io RSS（新 GroupsIoCollector）：窗口仅 20 条无线程头，
  线程化靠批次内主题链 + resolve_thread 无头回复回落（90 天窗）；日历噪音 `^Event:` 已过滤
- nuttx → Apache PonyMail（新 PonyMailCollector）：stats.lua 索引（body 截断 203 字符）
  + email.lua 正文，真实 RFC 线程头
- riscv-eco 入口偏差：需求指定的 sw-dev@groups.riscv.org 已迁 Google Groups（无机器可读
  feed），实取 apps-tools-software HC（低频，月级消息，7 天窗口常为 0 属正常）
- 端口：后端 8620 / 前端 5180（避开 market_signal_hub 占用的 8600/5173）
