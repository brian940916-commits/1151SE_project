# 1151 軟體工程學期專案｜管院空間、借用與排課系統

## 團隊共用測試站

**請大家統一使用這個網址進行線上功能測試：** <https://1151-se-project-five.vercel.app/spaces>

開啟連結即可瀏覽教室，無須在本機啟動服務。測試預約、審核或志願排課時，請從導覽列點選「登入」，使用下方的 [Demo 帳號](#demo-登入)切換角色。

**組員開工前必讀**　[純 Python 全端重構協作契約](docs/refactor-contracts.md)列出共用技術、登入方式、樣板和目錄。[團隊開發規範](docs/team-guidelines.md)記錄分工、共用資料與業務規則。

## Demo 登入

從導覽列開啟「登入」（`/auth/login`），即可使用以下公開測試帳號體驗不同角色的功能。三組帳號皆已核准，請勿更改共用密碼。

| 身分 | 帳號 | 密碼 |
| --- | --- | --- |
| 管理員 | `admin` | `admin65398` |
| 老師 | `teacher` | `teacher40148` |
| 學生 | `student` | `student93971` |

## 測試站如何串接

網站部署在 **Vercel**，由 **FastAPI** 處理網頁與 API 請求，資料儲存在 **Neon PostgreSQL**。以開啟教室清單為例：

1. **接收請求**：瀏覽器開啟 `/spaces` 時，Vercel 依照 [vercel.json](vercel.json) 將請求轉交給 Python 入口 [api/index.py](api/index.py)，由 FastAPI 找到對應的路由。
2. **查詢資料**：[教室清單路由](api/app/routers/spaces.py) 透過 [資料庫連線模組](api/app/db.py) 查詢 `rooms` 資料表。後端從環境變數 `DATABASE_URL` 讀取 Neon 連線字串，使用 SQLAlchemy 管理連線池，並透過 psycopg 執行 SQL。
3. **顯示網頁**：FastAPI 將查詢結果依樓層分組，交給 Jinja2 套用 [教室清單樣板](templates/spaces/list.html)，再將產生的 HTML 回傳給瀏覽器。

測試站共用同一個資料庫。測試借用審核時，可先用學生帳號送出申請，再換管理員帳號到同一個網址查看並審核該筆申請。

## 專案功能

| 入口 | 使用方式 |
| --- | --- |
| 教室清單 `/spaces` | 訪客可依樓層或平面圖找教室，查看容量、設備及 360° 示意全景。從詳情頁可直接前往該教室的借用日曆。 |
| 空間與物品預約 `/bookings/calendar` | 登入後按週查看占用狀態，選擇教室、時段及物品。申請人可在「借用紀錄」取消本人尚未逾期的待審申請。管理員負責審核、借出及歸還。 |
| 志願排課 `/scheduling` | 老師管理自己的課程與志願，管理員可指派老師、排定正式課表、檢視衝突及審核調課。 |

志願不占用教室。正式課表和已核准或借出中的預約會互相檢查時段，前一筆結束時可接續下一筆。借用物品的可用數量依各教室同時段的合計用量計算。

## 共用登入與管院教室清單

訪客可瀏覽教室。學生註冊後可立即登入；老師帳號須由管理員在「帳號審核」核准後才能登入。登入後可讀取目前身分並登出。管理員從本機命令建立。公開註冊帳號限 3–40 個英數字、點、底線或短橫線，大小寫視為相同。密碼至少 8 個字元，網頁註冊時需再次輸入以確認。

### 管理員操作

- 新增或編輯教室時，樓層限 `B1`、`1`、`2`、`3`、`4`、`5`。既有資料若使用其他格式，教室會列在清單末端的「樓層待確認」。從該教室的詳情頁進入「編輯教室資料」，選擇正確樓層再儲存。
- 在「教室詳情 → 編輯教室資料」展開「刪除教室」，輸入房號確認。刪除會一併移除詳情與照片。任何借用、志願、正式課表或調課紀錄都會阻止刪除，包含已結束的紀錄。要停止接受新申請，可取消「開放借用」並選「禁止排課」。
- 在「志願排課」點課程旁的「詳」，選擇已核准的授課老師並儲存。系統會檢查正式課表與已核准的調課時段。若已開始上課、有待審調課或時段衝突，整筆變更會被拒絕。改派成功後，新老師可管理課程與志願，已停用的課表保留原老師。

## 在自己的電腦啟動 FastAPI

開發環境使用 Python 3.11 以上與 PostgreSQL。FastAPI 由 Uvicorn 啟動，重構後的網頁由同一個服務渲染 Jinja2 樣板。先在 PostgreSQL 建立本專案專用的資料庫與具建表權限的帳號。在專案根目錄執行以下 PowerShell 指令：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在本機編輯 .env，把 DATABASE_URL 換成自己的資料庫連線字串（密碼含 URL 特殊字元需百分比編碼）。不要將 .env 上傳 GitHub。首次設定時，使用下列指令在本機產生兩把獨立金鑰，將輸出填入 .env 的同名欄位。已有金鑰時請保留原值。

```powershell
.\.venv\Scripts\python.exe -c "import secrets; from cryptography.fernet import Fernet; print('JWT_SECRET='+secrets.token_urlsafe(48)); print('TOTP_KEY='+Fernet.generate_key().decode())"
```

正式環境請在 Vercel 設定專用的 `JWT_SECRET` 和 `TOTP_KEY`，所有執行個體共用相同設定。先套用 `database/migrations/009_user_totp.sql` 再切換程式。更換簽章金鑰會讓舊 JWT 失效。請妥善備份驗證器加密金鑰，直接替換會造成既有驗證器密鑰無法解密。

接著執行以下指令。

```powershell
.\.venv\Scripts\python.exe api/manage.py init
.\.venv\Scripts\python.exe api/manage.py create-admin myadmin
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir api --host 127.0.0.1 --port 8000
```

服務啟動後，在瀏覽器開啟 `http://127.0.0.1:8000/spaces` 查看教室。從導覽列進入登入或註冊頁。管理員登入後可從「帳號審核」核准或退回老師申請。API 文件位於 `http://127.0.0.1:8000/docs`。

`init` 可重複執行。管理員核准老師申請前應確認申請身分。密碼以加鹽 PBKDF2 雜湊保存；API 登入回傳有效八小時的 bearer token，API 登出時撤銷該 token。本機預覽採用 HTTP 回環位址。

### 更新既有的本機資料庫

拉取新版後，確認 `DATABASE_URL` 指向自己的開發資料庫，再執行 `.\.venv\Scripts\python.exe api/manage.py init`。這會依序套用遷移檔、初始資料與教室詳情，無須重建資料庫或重建管理員。

[遷移檔 008](database/migrations/008_seed_history.sql) 建立 `seed_history`。首次執行新版初始化時，只有空的教室目錄會匯入 34 間預設教室。已有教室的目錄會保留原清單。完成後，即使刪光教室再執行 `init`，也不會補回已刪除的教室。

## 本機測試

**請使用獨立、可清空的 PostgreSQL 測試資料庫。** [測試設定](tests/conftest.py) 會在每個使用 `api` 的測試前重建 `public` schema。資料庫名稱必須以 `_test` 結尾。未設定 `SCHEDULING_TEST_DATABASE_URL` 時，相關測試會跳過。

先建立專用的 `se_test` 資料庫，再於新的 PowerShell 視窗執行下列指令。請依本機設定調整連線帳號及連接埠，勿使用團隊共用資料庫。三支獨立腳本直接修改 `DATABASE_URL` 指向的資料，最後再跑 pytest。測試完畢請關閉該視窗，避免啟動開發服務時沿用測試連線。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:SCHEDULING_TEST_DATABASE_URL = "postgresql://postgres@127.0.0.1:5432/se_test"
if ($env:SCHEDULING_TEST_DATABASE_URL -notmatch '^postgresql://[^/]*@127\.0\.0\.1:\d+/\w+_test$') {
    throw "請確認使用本機專用測試資料庫"
}
$env:DATABASE_URL = $env:SCHEDULING_TEST_DATABASE_URL
.\.venv\Scripts\python.exe api/manage.py init
.\.venv\Scripts\python.exe tests/test_admin_management.py
.\.venv\Scripts\python.exe tests/test_ssr_web.py
.\.venv\Scripts\python.exe tests/test_e2e_database.py
.\.venv\Scripts\python.exe -m pytest -q
```

## 既有測試站升級流程

1. 在 Neon 的 SQL Editor 選擇與 Vercel 的 DATABASE_URL 相符的分支及資料庫。已套用 001 至 008 的站台只需執行 [009_user_totp.sql](database/migrations/009_user_totp.sql) 全文。此腳本只建立驗證器資料表，不會匯入本機教室資料。
2. 執行下方查詢，確認三個欄位都回傳表名。若有空值，先核對資料庫及既有 migrations。

```sql
SELECT to_regclass('public.users') AS users_table,
       to_regclass('public.auth_sessions') AS sessions_table,
       to_regclass('public.user_totp') AS totp_table;
```

3. 按上方的金鑰產生指令設定 Vercel Production 的 JWT_SECRET 及 TOTP_KEY。若已設定請保留。單獨儲存每個值，保留結尾的等號。不要把金鑰貼到 SQL Editor 或提交至 GitHub。
4. 確認資料表與金鑰就緒後再合併到 main。部署完成後重新登入，使用個人測試帳號驗證綁定與二次登入。若要在 Preview 測試，請使用獨立的測試資料庫及金鑰。

## 同一瀏覽器使用多個帳號

登入後點選「新分頁登入」，即可在另一個普通分頁使用不同帳號。重新整理保留身分，登出只撤銷本分頁的工作階段。更改密碼、啟用或停用兩步驟驗證仍依帳號安全規則撤銷其他工作階段。

瀏覽器需啟用 JavaScript 與分頁儲存空間。每個分頁以隨機識別碼區分站內路徑，JWT 與表單驗證碼保存在該路徑的 HttpOnly Cookie。識別碼本身不提供登入權限。直接呼叫 API 的用戶端仍可用原本的 Bearer 憑證。分頁隔離適合角色測試，共用電腦請在離開前逐一登出。

## 兩步驟驗證與平面圖

- 登入後選「兩步驟驗證」，輸入目前密碼，使用驗證器 App 掃描 QR Code 或輸入設定金鑰。十分鐘內以密碼與六位數動態碼確認，再將單次復原碼另存於安全處。啟用或停用會登出所有裝置。請用個人帳號測試，避免鎖住共用 Demo 帳號。
- 已綁定的帳號須在密碼驗證後五分鐘內完成第二步。驗證碼每 30 秒更換，已使用的時段不可重用。連續五次驗證失敗會暫停五分鐘。使用復原碼登入會換發新的單次復原碼。遺失手機時可用新復原碼和密碼停用，再重新綁定。
- API 呼叫 `POST /api/auth/login`。若收到 `requires_2fa: true`，將最新的 `challenge` 和字串 `code` 送至 `POST /api/auth/verify`。成功後取得八小時 HS256 JWT，使用復原碼時另回傳 `recovery_code`。伺服器會檢查簽章、期限、簽發者、受眾及資料庫工作階段。登出可立即撤銷憑證。升級前的舊憑證須重新登入。
- 管理員從上方「新增教室」選擇樓層，點選白色房間或從選單選取房號。系統會帶入可修改的空間名稱，儲存後原方框會變藍。點選新增頁的藍色房間可直接編輯資料。在教室清單的平面圖點選藍色房間則可查看詳情。
- 平面圖依樓層和房號配對，房間數量、形狀及位置固定。未對應原圖的舊資料仍保留在教室清單及圖下方。

## 組員串接

| 方法 | 路徑 | 用途 |
| --- | --- | --- |
| GET | /api/rooms | 訪客可讀取 room_id、room_code、name、floor、capacity、is_bookable、is_schedulable。 |
| POST | /api/admin/rooms | 管理員新增教室。樓層格式錯誤回傳 422，房號重複回傳 409。 |
| DELETE | /api/admin/rooms/{room_id} | 管理員刪除教室。成功回傳 204，教室不存在回傳 404，有關聯紀錄回傳 409。 |
| PUT | /api/scheduling/courses/{course_id} | 傳入 title 修改課名。只有管理員能指定不同的 teacher_id，改派衝突回傳 409。 |
| POST | /api/auth/register | JSON 含 username、password、role（student 或 teacher）。學生回傳 approved，老師回傳 pending，重複名稱回傳 409。 |
| POST | /api/auth/login | JSON 含 username、password，成功回傳 access_token。 |
| GET | /api/auth/me | 帶 Authorization: Bearer 憑證，取得 user_id、username、role、approval_status。 |
| POST | /api/auth/logout | 帶原憑證，撤銷此登入。 |
| GET | /api/admin/pending | 管理員查詢待審帳號。 |
| POST | /api/admin/users/{user_id}/review | 管理員送出 status 為 approved 或 rejected。已處理的申請回傳 409。 |

從 `app.auth` 匯入 `current_user` 或 `admin`，搭配 FastAPI 的 `Depends` 使用。兩者優先讀取 Bearer 憑證，瀏覽器則可用登入表單設定的八小時 HttpOnly Cookie（分頁路徑使用 `tab_access_token`，舊版無前綴請求使用 `access_token`）。登出會撤銷伺服器端憑證。頁面繼承 `templates/base.html`，使用 `app.pages.page` 傳入登入者和表單 CSRF 欄位。修改資料的網頁表單用 `Depends(verify_form)` 驗證；以 Cookie 呼叫需登入的寫入 API 時，將頁面表單的 `csrf` 值放入 `X-CSRF-Token` 標頭。Bearer 用戶端維持原呼叫方式。

## 教室資料與照片來源

教室清單按樓層顯示校方公開封面，點選教室可查設備、管理單位及借鑰匙說明。教室詳情透過 `room_id` 關聯 `room_profiles`。同步後執行 `python api/manage.py init` 建表並補入校方資料，重跑會保留已維護的詳情。照片由校方網站載入，詳情頁提供原始資料連結。

管理員可在詳情頁選「編輯教室資料」修改名稱、樓層、容量、設備、管理單位與借鑰匙方式。單獨啟動本模組時，詳情頁顯示「借用功能待整合」。掛載借用模組的 `calendar_page` 路由後，詳情頁會自動顯示借用入口並帶入目前的 `room_id`。

34 間預設教室共用 Jordan Pond 示意全景，從教室詳情頁可開啟 360° 導覽。課程展示只需示意，無須逐間實拍。管理員如需替換全景，可上傳寬高比為 2:1 的等距柱狀全景照片。

管理員從教室詳情頁進入「管理這間教室的照片」，可上傳、更換或移除封面及詳情照片。上傳的圖片會轉成 WebP，和對應的教室編號一起保存在 PostgreSQL。移除詳情照片後，公開頁會優先以現有封面補位。

取自[暨大國企系教室空間](https://www.ibs.ncnu.edu.tw/index.php/resources/space-classroom)三頁目錄，收錄教室、研討室、會議室及會議廳共 34 筆，含管 B11、B15。排除教 A 系列、辦公室、研究室與咖啡空間。容量採目錄標示；管 451 在目錄為 20 人，[資管系預約系統](https://newroom.im.ncnu.edu.tw/)標示 12 人，暫以空值表示待確認。借用與排課資格也使用空值表示待確認。借用資格待確認時仍可送件，由管理員依序分發。
