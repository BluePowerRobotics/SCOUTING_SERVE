import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { getHealth } from '../api/client';
import { isAdmin } from '../lib/auth';

const POLL_MS = 30_000;

/** P5 演练红条：偏移生效时全站提示，防比赛日带着偏移跑（docs/17 §6）。 */
export function TimeOffsetBanner() {
  const [offsetSeconds, setOffsetSeconds] = useState(0);

  useEffect(() => {
    let alive = true;
    const load = () => {
      getHealth()
        .then((health) => {
          if (!alive) return;
          const value = Number(health.time_offset_seconds ?? 0);
          setOffsetSeconds(Number.isFinite(value) ? value : 0);
        })
        .catch(() => {
          // 健康检查失败不弹红条，网络问题交给 OfflineBanner
        });
    };
    load();
    const timer = window.setInterval(load, POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, []);

  if (!offsetSeconds) return null;

  const sign = offsetSeconds > 0 ? '+' : '-';
  const abs = Math.abs(offsetSeconds);
  const hours = Math.floor(abs / 3600);
  const minutes = Math.floor((abs % 3600) / 60);

  const admin = isAdmin();

  return (
    <div className="time-offset-banner" role="alert">
      演练时间偏移生效中：服务器时间 = 真实时间 {sign}
      {hours} 小时 {minutes} 分。
      {admin ? (
        <>
          比赛日请到
          <Link to="/admin">后台维护 → 时间偏移</Link>
          点「清零」。
        </>
      ) : (
        <>比赛日请让管理员到后台把时间偏移清零。</>
      )}
    </div>
  );
}
