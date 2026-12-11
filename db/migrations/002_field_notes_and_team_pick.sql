-- 002_field_notes_and_team_pick.sql
-- v0.2 迁移（docs/04-数据库设计.md §13.1 + §13.2）。只增不删。
--
-- 注意：SQLite 没有 ``ADD COLUMN IF NOT EXISTS``，本文件里的 ALTER 手工跑第二次会报
-- ``duplicate column name: field_notes``（预期行为，不是坏库）。幂等由 init_db() 的
-- ensure-column（先查 PRAGMA table_info 再加列）保证；手工执行前先确认该列还不存在。
--
-- 本文件是「给人看的、可手工执行」的等价副本：应用启动时由
-- backend/app/db/schema.py 的 init_db() 自动完成同样的动作
-- （DDL 追加 team_pick + PRAGMA table_info 补 field_notes 列 + user_version=2），
-- 所以现场不需要手动跑这个文件。保留它是为了：① 备份恢复后可用 sqlite3 手工对齐
-- ② 让 schema 变更在仓库里有可审阅的文本记录（AGENTS.md §6：迁移脚本只增不删）。
--
-- 用法：sqlite3 data/scouting.db < db/migrations/002_field_notes_and_team_pick.sql

-- §13.1 每题「+」补充文字的容器（D-139）。
-- 形状 {"字段key": "文字"}；NULL 与 '{}' 都表示无补充；存量行一律 NULL，不回填。
-- 与 payload 严格分开：不参与聚合/排序/CSV 列，只在详情与简报的折叠块原样展示。
ALTER TABLE raw_response ADD COLUMN field_notes TEXT;

-- §13.2 建议选盟（D-132）：一支队一行的人工标记，不是历史流水。
-- 三键全空时接口 DELETE 该行（表级 CHECK 也不允许全 NULL 的行）。
CREATE TABLE IF NOT EXISTS team_pick (
    team_key   TEXT PRIMARY KEY REFERENCES team(team_key) ON DELETE CASCADE,
    status     TEXT CHECK (status IN ('candidate','picked','excluded')),
    stars      INTEGER CHECK (stars BETWEEN 1 AND 5),
    note       TEXT,
    updated_by TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    CHECK (status IS NOT NULL OR stars IS NOT NULL OR note IS NOT NULL)
);

-- §13.5 迁移完成后把库版本推到 2（v1 → v2 原地升级，不重建表、不丢数据）。
PRAGMA user_version = 2;
