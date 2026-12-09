"""SCOUTING_SERVE 后端应用包。

目录约定（D-073 冻结）：
    backend/app/main.py      FastAPI 入口
    backend/app/api/         路由，按端点分文件
    backend/app/db/          连接、建表、仓储层
    backend/app/core/        配置加载、校验、图片、CSV、备份、日志
"""

API_VERSION = "1.0.0"
SCHEMA_VER = 1
