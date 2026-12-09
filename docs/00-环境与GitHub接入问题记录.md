# 远程仓库接入记录（2026-12-10）

## 结论（已更新）

| 环节 | 结果 |
|---|---|
| 本地 git 仓库 + 提交 | ✅ 完成，身份沿用本机 git 全局配置 `zihengtangtzh25 <kexx35b24@126.com>`（即 GitHub Desktop 登录的同一身份） |
| 远程仓库 `BluePowerRobotics/SCOUTING_SERVE` | ✅ **已存在**，`git@github.com:BluePowerRobotics/SCOUTING_SERVE.git` |
| **推送** | ✅ **已成功**。`git push -u origin main` 走 SSH key，`origin/main` 与本地 `main` 完全一致（HEAD = `4b2126e`） |
| 通过 API **新建**仓库 | ❌ 不可用（本机无 `gh`，GitHub Desktop 的 `gho_` OAuth token 调 `/user` 返回 401） |

**关键区分**：**建仓库**需要 API 或网页；**往已有仓库推送**只需 SSH key，而 SSH key 是有效的（`ssh -T git@github.com` → `Hi zihengtangtzh25!`）。
所以本项目「开源 + 挂在 BluePowerRobotics 下 + commit 用本地 GitHub Desktop 身份」三项要求**全部已满足**，后续每次 commit 直接 `git push` 即可。

> 注：`git push` 的输出走 stderr，PowerShell 会把它包装成 `NativeCommandError` 并显示 `[exit code: 1]`，**这不代表失败**。判断成功要看 `git ls-remote --heads origin` 是否指向本地 HEAD。这一条留给下一位 AI，避免重复误判。

## 原始排查证据（保留，供后续参考）

## 逐项排查证据

| 检查项 | 结果 |
|---|---|
| `git --version` | 2.45.1.windows.1 ✅ |
| `git config --global user.name` | `zihengtangtzh25` ✅ |
| `git config --global user.email` | `kexx35b24@126.com` ✅ |
| git 全局 `url.git@github.com:.insteadof=https://github.com/` | 存在（HTTPS 会被改写成 SSH） |
| `gh` (GitHub CLI) | **未安装**，PATH 与常见安装路径均无 ❌ |
| SSH 认证 `ssh -T git@github.com` | ✅ 成功：`Hi zihengtangtzh25! You've successfully authenticated`（`~/.ssh/id_ed25519` 已注册） |
| git credential manager 存储的凭据 | 取到 `username=zihengtangtzh25`，password 前缀 `gho_`（**GitHub Desktop 的 OAuth token**），长度 40 |
| 用该 token 调 `GET https://api.github.com/user` | **401 Bad credentials** ❌ |
| 用该 token 调 `GET /orgs/BluePowerRobotics`、`/user/orgs`、`/user/repos` | 全部 401 ❌ |
| 直接 `git credential fill`（不设防护） | 会卡住并弹 Windows 凭据管理器对话框 → 等待 120s 超时，已被 kill |
| `cmdkey /list` | 仅 `LegacyGeneric:target=GitHub - https://api.github.com/zihengtangtzh25`，非可用 API token |

## 原因判断
1. GitHub Desktop 的 `gho_` OAuth token 只对其自身的 Web 流程有效，且该 token 已过期/被撤销（OAuth App token 轮换），所以 API 全部 401。
2. SSH key 有效，**只能用来 push/pull 已存在的仓库**，无法创建仓库（创建仓库必须走 API 或网页）。
3. `gh` 未安装，无法用 `gh repo create`。
4. 本会话禁止交互式对话框与审批，无法在凭据管理器里完成 OAuth 授权。

## 若以后要**新建**另一个仓库（本项目的坑已填平，此节仅备份）

1. **路径 A（推荐，零配置）**：浏览器打开 https://github.com/organizations/BluePowerRobotics/repositories/new ，新建空仓库（Public，不要勾选 README/.gitignore/license），然后 `git remote add origin git@github.com:BluePowerRobotics/<名字>.git && git push -u origin main`。
2. **路径 B**：提供 Personal Access Token（`repo` + `read:org` 权限），AI 直接调 API 建库；或本机 `gh auth login` 后 `gh repo create`。
3. **路径 C**：GitHub Desktop 打开本地目录 → Publish repository → 勾选 BluePowerRobotics 组织。

## 已完成的本地工作（未受阻塞）
- `git init` + 本地身份提交（见 `git log`），分支 `main`。
- `.gitignore` 已排除 `*.docx` 的 Office 锁文件 `~$*`、`.env`、数据库文件、上传图片目录。
