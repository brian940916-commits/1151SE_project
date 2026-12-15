-- 記錄已執行的初始資料匯入，避免重跑 init 時補回已刪除的教室。
CREATE TABLE IF NOT EXISTS seed_history (
    seed_name text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
