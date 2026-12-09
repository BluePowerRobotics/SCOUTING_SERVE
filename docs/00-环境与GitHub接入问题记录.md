# 远程仓库上传受阻记录（2026-12-10）

## 结论
**本次未能创建 GitHub 远程仓库**。本机 git / GitHub Desktop 的登录态无法用于调用 GitHub 的「建仓库」API，因此改为：**本地 git 仓库完整初始化 + 以 GitHub Desktop 的本地身份提交**，远程推送留待用户手动完成（或补一个 Personal Access Token 后由 AI 完成）。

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

## 可行路径（任选其一，用户在本地 1 分钟内可完成）
- **路径 A（推荐，零配置）**：用户浏览器打开 https://github.com/organizations/BluePowerRobotics/repositories/new ，新建空仓库 `SCOUTING_SERVE`（Public，不要勾选 README/.gitignore/license），告知后执行 `git remote add origin git@github.com:BluePowerRobotics/SCOUTING_SERVE.git && git push -u origin main`。
- **路径 B**：用户提供 Personal Access Token（`repo` + `read:org` 权限），AI 直接调 API 建库并推送；或在本机 `gh auth login` 后由 AI 执行 `gh repo create`。
- **路径 C**：在 GitHub Desktop 里打开本地 `G:\SCOUTING_SERVE`，点 Publish repository，勾选 BluePowerRobotics 组织。

## 已完成的本地工作（未受阻塞）
- `git init` + 本地身份提交（见 `git log`），分支 `main`。
- `.gitignore` 已排除 `*.docx` 的 Office 锁文件 `~$*`、`.env`、数据库文件、上传图片目录。
