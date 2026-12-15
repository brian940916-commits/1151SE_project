# 115-1 管院空間、借用與排課系統

## 開始工作

- 使用繁體中文與組員溝通，沿用介面中的教室、借用、志願與正式課表用語。
- 先執行 `git status -sb`，確認目前的儲存庫、分支與既有修改。相鄰資料夾可能有另一份專案，請以本檔所在目錄為根目錄。
- 先讀 `README.md` 的相關段落。跨模組介面參考 `docs/refactor-contracts.md`，分工與業務規則參考 `docs/team-guidelines.md`。文件與目前行為有差異時，核對路由、資料表及測試並指出差異。

## 程式配置

- `api/app/main.py` 組裝 FastAPI 路由與靜態檔案。`api/app/routers/` 同時提供 REST API 和網頁路由。修改共用邏輯時，檢查兩種入口。
- `templates/` 放 Jinja2 樣板，`templates/base.html` 提供共用導覽，`static/site.css` 提供樣式。互動週課表的 JavaScript 位於 `templates/scheduling/index.html`。
- 身分與權限沿用 `api/app/auth.py`。網頁使用全站登入 Cookie，異動表單使用 `verify_form` 與 `csrf`，以 Cookie 呼叫異動 API 時帶上 `X-CSRF-Token`。保留 Bearer API 的相容性。
- PostgreSQL 連線使用 `api/app/db.py` 的 `connect()`。結構異動在 `database/migrations/` 新增依序編號、可重複執行的 SQL，並驗證既有資料可升級。

## 本機開發

使用 Python 3.11 以上與 PostgreSQL。在根目錄以 PowerShell 執行，已有虛擬環境時可略過建立步驟。

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

確認 `DATABASE_URL` 指向本機開發資料庫後，再初始化資料表並啟動服務。`api/manage.py init` 會執行 migrations、seed 與教室資料 SQL。

```powershell
.\.venv\Scripts\python.exe api/manage.py init
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir api --host 127.0.0.1 --port 8000
```

本機入口為 `http://127.0.0.1:8000/spaces`，API 文件位於 `/docs`。保護 `.env`、連線字串與工作階段憑證，避免寫入版控或測試輸出。

## 跨模組規則

- 使用 `room_id`、`user_id` 關聯資料。教室排課資格有三種狀態，待確認可填志願，開放才可正式排課，禁止時不可新增志願。保留有借用或排課歷史的教室。
- 教室新增、編輯、樓層選單及排序共用 `api/app/routers/spaces.py` 的 `FLOORS`。借用日曆與排課工作台共用 `list_rooms()`。舊資料的未知樓層排在最後，列入「樓層待確認」，避免把樓層直接轉成整數。
- 刪除教室前取得借用與排課共用的交易鎖，保留借用、志願、課表與調課的外鍵限制。重跑 `init` 時以 `seed_history` 判斷是否已匯入預設教室，測試刪除最後一間後仍不會被補回。
- 改派老師限管理員操作。檢查已核准的教師身分、已開始的課程、待審調課及含調課例外的時段衝突。在同一筆交易更新課程與有效課表，保留停用系列的原教師。
- 借用與排課共用 `api/app/services/availability.py` 的衝突判斷。志願不占用教室，相鄰時段可銜接。核准、調課與取消應在同一交易內鎖定相關資料、重查狀態再寫入。
- 申請人只能撤回本人尚未逾期的待審申請。取消時同步釋出物品並保留紀錄。驗證器材庫存時涵蓋跨教室的重疊時段。
- 排課工作台以 `/api/scheduling/bootstrap` 取得側欄統計，搭配 `/api/scheduling/calendar` 取得週課表。維持批次查詢及教師資料範圍，避免每門課各發請求。

## 驗證與部署

- `tests/conftest.py` 的 `api` fixture 會在每個測試前重建 `public` schema。先將 `SCHEDULING_TEST_DATABASE_URL` 指向獨立、可清空且名稱以 `_test` 結尾的 PostgreSQL 資料庫。缺少此變數時整合測試會跳過。單獨執行直接使用 `DATABASE_URL` 的測試腳本前也要確認目標。
- 在根目錄執行 `.\.venv\Scripts\python.exe -m pytest -q`。教室變更檢查 `tests/test_room_floors.py`、`tests/test_room_deletion.py`，跨模組變更檢查 `tests/test_cross_module_integration.py`、`tests/test_booking_review.py` 與相關排課測試。回報通過、失敗及跳過的結果。
- 完整驗收另依 README「本機測試」執行三支獨立腳本。這些腳本會直接修改 `DATABASE_URL` 指向的資料庫，不能在共用測試站執行。
- 網頁變更透過本機網站驗證相關角色的操作、重新整理及錯誤狀態。借用與排課異動使用隔離測試資料。
- 線上服務由 `vercel.json` 導向 `api/index.py`，函式與 Neon 資料庫同在新加坡。推送 `main` 會觸發部署。依使用者指定的範圍提交或部署，部署後核對提交版本、Vercel 狀態與線上頁面。
