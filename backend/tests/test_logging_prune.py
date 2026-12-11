"""A8 日志轮转的回归测试：启动清理必须真能删、且不能误删当天/非日志文件。"""

from datetime import date, timedelta


def _log(dir_path, days_ago: int):
    name = f"app-{(date.today() - timedelta(days=days_ago)).strftime('%Y%m%d')}.log"
    path = dir_path / name
    path.write_text("x" * 100, encoding="utf-8")
    return path


def test_prune_logs_removes_old_days(tmp_path):
    from app.core.logging_setup import _prune_logs

    old = _log(tmp_path, 40)
    recent = _log(tmp_path, 3)
    today = _log(tmp_path, 0)
    junk = tmp_path / "app-notadate.log"
    junk.write_text("x", encoding="utf-8")

    _prune_logs(tmp_path, keep_days=30)

    assert not old.exists()
    assert recent.exists() and today.exists() and junk.exists()


def test_prune_logs_caps_total_size_oldest_first(tmp_path):
    from app.core.logging_setup import _prune_logs

    oldest = _log(tmp_path, 3)
    older = _log(tmp_path, 2)
    newest = _log(tmp_path, 1)
    # 每个文件 100 字节，上限 150 → 只留最新的一个
    _prune_logs(tmp_path, keep_days=30, max_bytes=150)

    assert not oldest.exists() and not older.exists()
    assert newest.exists()
