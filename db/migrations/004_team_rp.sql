-- 004_team_rp.sql
-- v4 迁移（docs/04-数据库设计.md §14，D-164，2026-12-13）：新增 team_rp 官方 RP 快照。
--
-- 问题：报告里的「RP贡献」列以前恒为 null（D-131 留给「从官网拉」）。现在由后台
-- 以 FTCScout 导出 CSV 上传（POST /api/admin/import-rp），一队一行，覆盖式写入。
--
-- 与 team_pick 的区别：team_pick 是人工判断；team_rp 是官网测量值，不参与任何计算，
-- 只原样进报告（rp_estimate）——口径只有官网一个真值源，本地不自造。
--
-- 注意：本文件幂等（IF NOT EXISTS）。应用启动时由 backend/app/db/schema.py 的
-- init_db() 自动建表（DDL 里带 team_rp），随后 PRAGMA user_version = 4。
-- 现场不需要手动跑；保留它是给备份恢复后手工对齐用的可审阅文本记录。
--
-- 用法：sqlite3 data/scouting.db < db/migrations/004_team_rp.sql

CREATE TABLE IF NOT EXISTS team_rp (
    team_key       TEXT PRIMARY KEY REFERENCES team(team_key) ON DELETE CASCADE,
    event_code     TEXT NOT NULL DEFAULT '',
    rank           INTEGER CHECK (rank IS NULL OR rank > 0),
    rp             REAL NOT NULL CHECK (rp >= 0),
    matches_played INTEGER CHECK (matches_played IS NULL OR matches_played >= 0),
    source         TEXT NOT NULL DEFAULT 'ftcscout',
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

PRAGMA user_version = 4;
