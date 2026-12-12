-- 003_drop_team_city_org.sql
-- v3 迁移（docs/22 §2.1，2026-12-12）：删掉 team.city / team.organization。
--
-- 理由：这两列唯一的写入路径是队伍 CSV 的额外列（D-036 遗留）；清库后既无
-- 表单输入位、也无任何导出需求（CSV 只导 team_number,team_name），审计确认
-- 27 个字段里和会话里都没有用到它——留着只是噪声（docs/18 §2、docs/21 §3.3）。
--
-- 注意：SQLite 的 DROP COLUMN 需要 ≥ 3.35。应用启动时由 backend/app/db/schema.py
-- 的 init_db() 自动完成同样动作（_migrate：version<3 时按 PRAGMA table_info 逐列删，
-- 然后写 PRAGMA user_version = 3），所以现场**不需要**手动跑这个文件。
-- 本文件保持「给人看的、可手工执行的等价副本」：备份恢复后可手工对齐，
-- 也算 schema 变更在仓库里有可审计的文本记录（AGENTS.md §6：迁移脚本只增不删）。
--
-- 幂等性：本文件不幂等。在已有库上重复执行会报「no such column」，这是预期行为；
-- 手工执行前先确认列还在：
--   SELECT name FROM pragma_table_info('team') WHERE name IN ('city','organization');
--
-- 用法：sqlite3 data/scouting.db < db/migrations/003_drop_team_city_org.sql

ALTER TABLE team DROP COLUMN city;
ALTER TABLE team DROP COLUMN organization;

PRAGMA user_version = 3;
