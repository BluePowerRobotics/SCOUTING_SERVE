# AGENTS.md — 新 AI 上手入口

> **读这一份就够开工。** 本项目全程由 AI Agent 搭建/维护/修复，所以这里既是交接文档，也是强制约束。

## 0. 先读什么（按顺序，别跳）

| 顺序 | 文件 | 为什么 |
|---|---|---|
| 1 | `README.md` | 项目是什么、谁用、现在到哪一步了 |
| 2 | `docs/questions/00-总览与作答指引.md` | 计划书里的七处结构性矛盾，**当前阶段的全部工作都围绕澄清它们** |
| 3 | `docs/decisions/` | 已经拍板的决策。**任何与技术选型有关的动作前必查** |
| 4 | `docs/01-计划书-v1.md` | 用户原始计划的忠实转录。注意它是"愿望"，不是"规格" |
| 5 | `docs/03-接口契约.md` | **已冻结的接口**。改动它需要走决策日志 |
| 6 | `docs/04-数据库设计.md` | **已冻结的表结构**。改动它同上 |

## 1. 当前阶段

**编码阶段（阻塞级问题已全部裁决）。**

- 前 234 条（A/B/C 卷）与 45 条实现层问题（D-实现层 卷）**已全部有结论**，见 `docs/decisions/01-需求裁决.md` 的 13 批共 109 条决策。
- **接口契约与表结构已冻结**（`docs/03`、`docs/04`）。写代码前先读这两份，不要自己发明字段名。
- 目录结构与 agent 分工已冻结，见 §6。
- 仍有几项**待用户提供**的输入（场地图），这些**不阻塞编码**，按 `TODO` 占位处理，见 `docs/02-目标书.md`。**2026-12-27 广州 #2 资格赛**：赛前已备份并清空全部业务数据（备份 `backups/20261227-023911/`），按用户提供的手册 `FTC手册-广州2.pdf` 导入 **24 支队**（`data/seed/teams_official_2026-12-27.csv`，我方 19725 标 `is_ally`），留痕见 `docs/32-明日队伍名单导入-2026-12-27.md`；**该场赛程（`event_match`）与 RP（`team_rp`）尚未导入**。2026-12-27 08:10 起另有赛事监测，08:17 按用户决议升级为两层：本地 Windows 任务 `SCOUTING_SERVE_OFFSET_DAEMON` 运行 `scripts/event_monitor.py --daemon`，每 60 秒检查并负责修改偏移（含重启恢复，运行到 20:05）；DSH 会话计划任务每 5 分钟运行 `--tick`，只负责本机/公网健康、新表单与冲突播报，并转播守护的偏移动作/问题（截止 20:00、20:05 收尾）。见 `docs/33-比赛日表单通知与自动偏移监测-2026-12-27.md`。上一场（2026-12-13，上海 #4，24 队 / 36 场 / 官方场均 RP，`SCHEMA_VER=4`）的赛程与 RP 已随清库移除，来源与复核方法见 `docs/25-官方资格赛赛程录入-2026-12-13.md`、`docs/26-官方RP导入-2026-12-13.md`，裁决见 `docs/decisions/05-官方RP数据接入裁决.md`（D-164~D-166，**取代 D-131 的「RP 恒 null」**）。发布域名已定死为固定域名 `scouting.bluepowerrobotics.org.cn`（docs/17 §12 Q4）；时间偏移按「配置界面选目标时间→与电脑时钟比对算偏移」实现（docs/17 §12 Q1）。

> 历史提醒（仍有效）：不确定的地方要**问**，不要自己编。用户是学生队伍，方案要能在现场被看懂和救活。

## 2. 硬性约定（来自用户计划书第六节，逐条都是硬要求）

1. **留痕** —— 动手前先写目标书 / 计划书 / 改进点，单独成文（`docs/`）。
2. **不单干** —— 按计划拆分 agent 并行执行，**接口先行**。禁止一个 agent 独自啃完一整个模块。
3. **接口不可篡改** —— 严格遵守 `docs/03-接口契约.md`。可以新增备用能力，但接口**未实现必须在文档里显式标注 `TODO(未实现)`**，相信其他 agent 会补上。
4. **以文字验证为主** —— 非必要不截图、不画图。用日志、断言、HTTP 响应文本自证。
5. **每次任务一个 commit，并当场 push** —— 标题简洁，正文一句话总结（见下方提交格式）。**commit 完立刻 `git push origin main`，不许攒**。攒着不推等于没做：远端落后时，用户看到的还是旧代码，而且一旦本机故障，未推送的提交全丢。
6. **保持本文件有效** —— 你是第 N 个 AI，请让第 N+1 个 AI 也能靠这份文件开工。

## 3. 提交格式

```
<类型>: <一句话，中文，动词开头>

<一句话总结这次任务做了什么>
```

类型：`init` / `docs` / `feat` / `fix` / `refactor` / `chore` / `test`

示例（真实存在于本仓库）：
```
init: 计划书转录为 Markdown 并建立仓库骨架
docs: 建问题清单总览与作答指引
```

- **禁止** `update`、`修改`、`wip`、`changes` 这类无信息量的标题。
- 一个 commit 只对应一个任务，不要把两件事塞进一个 commit。

## 4. 分支与冲突

- 多人/多 agent 并行时，**每人一个分支**，命名 `agent/<职责>-<模块>`，例如 `agent/frontend-survey-form`。
- 合并前**必须**确认自己没动别人契约里的接口。
- 改同一个文件前先 `git pull`，不要盲改。

## 5. 数据安全红线

- 真实队伍情报、机器人照片、队员个人信息 **一律不得提交进仓库**。
- `.gitignore` 已排除 `uploads/ media/ photos/ data/ *.db *.sql`，**不要用 `git add -f` 绕过**。
- 仓库是公开的。任何"赛场上拍到的别人家机器人"都属于第三方数据。

## 6. 目录约定（**已冻结，见 D-073**）

```
backend/                 # FastAPI，backend-agent 独占
  app/main.py
  app/api/               # 路由，按端点分文件
  app/db/                # 连接、迁移、仓储层
  app/core/              # 校验、配置加载、图片处理、备份
  config/forms.json      # ★ 唯一字段真相源，backend-agent 独占写
  config/members.json    # 队员名单
  tests/                 # pytest（D-107：覆盖 27 端点正常路径 + 契约字段断言）
frontend/                # React + Vite + TS，frontend-agent 独占
  src/pages/
  src/components/
  src/api/               # OpenAPI 生成的类型 + 请求封装
  dist/                  # npm run build 产物，被后端 StaticFiles 托管
docs/                    # captain 独占，全部文档，不得散落到别处
scripts/                 # infra-agent 独占：备份、CSV 导入
deploy/                  # infra-agent 独占：cloudflared 配置、start.bat
db/migrations/           # 迁移脚本，只增不删
```

**与旧版的差异**：不再用 `apps/web/` + `packages/schema/` 的多应用骨架。只有一个前端、一个后端，多一层目录只是增加解释成本。

### 谁改哪些文件（写错就是冲突）

| Agent | 独占目录 | 只读 |
|---|---|---|
| backend-agent | `backend/` | `docs/03` `docs/04` |
| frontend-agent | `frontend/` | `docs/03` |
| infra-agent | `scripts/` `deploy/` | `docs/04` |
| captain | `docs/` 全部 | — |

- **`backend/config/forms.json` 只有 backend-agent 能写**。前端的字段一律从 `GET /api/config/forms` 拿，**不得硬编码字段**。
- **只有 Captain 执行 `git commit`**（D-073）：各 agent 干完一个任务后由 Captain 统一提交，避免多 agent 抢 `index.lock`，也保证 commit 信息风格统一。

## 7. 给自己（下一个 AI）的提醒

- 这个项目**服务于一个真实比赛日**。所有设计问题的最终判据是：
  **"20 个队员在看台上、手里拿着手机、场馆 Wi-Fi 烂、比赛只剩 6 分钟就开打"时，它还能用吗？**
- 用户是学生队伍，不是运维团队。**任何需要命令行排障的方案都要有更笨的兜底。**
- 用户明确说过：**不确定的地方要问，不要自己编**。本阶段的问题清单就是因为这个原则才存在的。
- **远端是唯一的交付物。** 本地 commit 不算交付，`git ls-remote --heads origin` 指向本地 HEAD 才算。
  收工前自查一次：`git status --porcelain` 应为空、`git log origin/main..main` 应为空。
  （2026-12-11 的教训：本地攒了 10 个 commit 没推，用户看到的还是 17:21 的旧版本。）
- **文档不许散落在仓库根目录。** 除 `README.md`、`AGENTS.md` 外，所有 md 一律进 `docs/` 并带两位序号
  （`docs/08-…`、`docs/09-…`）。根目录出现游离 md 就是违纪。
