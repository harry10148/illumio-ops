# 架構與開發

給要評估、維護或修改 illumio-ops 的工程師。

## 1. 整體架構

一個 Python 行程，包含網頁伺服器與背景排程，資料存在兩個 SQLite 檔。沒有其他服務，也不需要另外安裝資料庫。

```
                   ┌───────────────── illumio-ops（單一行程）───────────────┐
瀏覽器 ──HTTPS──>  │ web/       Flask 與 cheroot，提供 API 和網頁           │
                   │   │                                                    │
                   │   v                                                    │
                   │ services/  收集、分析、告警、報表、SIEM、寫入 PCE      │ ──> 郵件、LINE、Telegram、
                   │   ^   │                                                │     Teams、Webhook、SIEM
                   │   │   ├──> domain/  判斷邏輯，純函式，不碰 I/O         │
                   │   │   ├──> store/   資料庫讀寫                         │
                   │   │   └──> pce/     PCE 的 REST API                    │ ──HTTPS──> PCE
                   │   │                                                    │
                   │ jobs/      排程，定時呼叫 services                     │
                   └──────────┬──────────────────────┬──────────────────────┘
                        data/app.sqlite         data/flows.sqlite
                        告警、報表、排程、      從 PCE 收集的流量、事件、
                        操作紀錄、SIEM 進度     清冊與分析結果
```

設定存在 `config/settings.json`，前端是 React 單頁應用程式，建置後的檔案放在 `illumio_ops/web/static/`。

**幾項基本決定**

| 決定 | 原因 |
|---|---|
| 不在主機安裝代理程式 | VEN 已經在收集，只透過 PCE API 取得 |
| 主要的 key 唯讀，修改政策用另一把 key | 出錯時影響不到生產環境；安全審查也容易說明 |
| 用 SQLite | 1,000 台的量在單一主機上足夠，客戶不必維護資料庫。兩個檔分開，流量的大量寫入不會擋住告警 |
| 沒有命令列操作介面 | 一種操作只有一個做法。主機上的指令只有安裝、備份、診斷與救援 |
| 離線安裝套件 | 許多客戶的環境不能連網際網路 |

## 2. 資料怎麼流動

```
 每 10 分鐘   收集流量 ─> 寫入 flows ─> 偵測器 ─> 告警規則 ─┐
 每 5 分鐘    收集事件 ─> 寫入 events ─> 告警規則 ──────────┤
 每 1 分鐘    系統檢查 ─> 告警規則 ─────────────────────────┤
                                                            v
                                                alerts、alert_deliveries
                                                            │
 每 1 分鐘    送出到期的通知 <──────────────────────────────┤
 每 30 秒     SIEM 轉送（各目的地記住自己送到哪裡）<────────┘

 每 1 小時    讀清冊；建立暴露面圖、勒索防護、竄改摘要、需要注意的清單
 每天         重讀前一天（補晚到的紀錄）、封存、清理過期資料、檢查憑證
```

- **收集**：每一輪從上次讀到的時間往回重疊一段再讀，流量 30 分鐘，事件 5 分鐘，因為 PCE 的流量會晚到。同一筆紀錄重讀時會更新，不會重複。失敗的時段會記成缺口，在頁面和報表上說明，不會當成沒有流量。
- **偵測**：判斷即時收集的資料，以及每天重讀時補到的晚到紀錄（告警會標明是晚到的）。回填的歷史不判斷，避免對舊資料告警。基準期沒滿時會說明「累積中」，不會顯示成沒有異常。
- **告警**：每個通道各有一筆派送紀錄。失敗後 1、5、15 分鐘重試，之後每 15 分鐘一次，直到告警滿 24 小時才放棄。
- **本機沒有的流量**：輕量模式直接向 PCE 讀取；早於保留天數時先讀封存檔，沒有封存才向 PCE 讀取。讀到的資料存到暫時的資料庫，用同一套 SQL 計算。報表用完就刪除；「調查」頁保留 30 分鐘，方便繼續點選。PCE 事件不會這樣補讀：只看本機，報表另外會讀封存檔。
- **報表**：先由各報表產生結構化的文件物件，再各自轉成 HTML、Excel 與郵件，所以三種格式的數字一定相同。

## 3. 程式結構

| 目錄 | 負責 | 不可以引用 |
|---|---|---|
| `domain/` | 判斷邏輯與資料型別：偵測器、告警規則、暴露面、報表文件 | 其他任何一層 |
| `store/` | `app.sqlite` 的讀寫；`store/flowdb/` 是 `flows.sqlite` | `services`、`web`、`jobs` |
| `pce/` | PCE API：重試、速率限制、非同步查詢、寫入政策 | `services`、`web`、`jobs` |
| `settings/` | 設定檔的結構、驗證與舊版升級 | `services`、`web`、`jobs` |
| `siem/` | CEF 與 JSON 格式、傳輸方式、遮罩 | — |
| `services/` | 把以上組合成功能 | `web`、`jobs` |
| `jobs/` | 排程 | `web` |
| `web/` | API 路由、登入、權限 | — |
| `migrate/` | 從 5.x 帶設定過來 | — |
| `crosscheck/` | 拿收集到的資料回頭和 PCE 比對的工具 | — |

`services/` 底下：

| 子目錄或檔案 | 負責 |
|---|---|
| `collect/` | 流量、事件、清冊的收集、回填、重讀、封存與清理 |
| `analysis/` | 執行偵測器、暴露面圖、切斷點試算、需要注意的清單 |
| `alerts/` | 判斷規則、維護時段、派送、訊息內容 |
| `reports/` | 各種報表與輸出格式。新增報表時在 `registry.py` 登記 |
| `siem/` | 各來源的讀取、進度、DLQ |
| `flowsource.py`、`eventsource.py` | 功能與頁面讀取流量、事件的**唯一入口**（收集與比對工具除外） |
| `quarantine.py`、`rule_schedules.py`、`fleet_write.py`、`rhc.py` | 會寫入 PCE 的四個功能 |

### 由測試守住的規則

`tests/gates/` 會檢查下列規則，違反時 CI 不會通過：

- 分層：上表的「不可以引用」。
- 每張資料表只有一個模組能寫入（登記在 `store/ownership.py`）。
- `services/` 與 `web/` 只能經由 `FlowSource`、`EventSource` 讀取流量與事件（收集除外），同一個數字在各處的算法才會相同。
- 每個 API 都有契約，每個契約前端都有使用。
- 每個設定欄位都有程式讀取。
- 介面文字一律放在 `illumio_ops/i18n/`，英文與繁中都要有。
- 文件裡的頁名、連結、產生的表格與程式一致。

### 資料庫變更

在 `store/migrations/` 或 `store/flowdb/migrations/` 新增下一個編號的 SQL 檔，服務啟動時會自動執行。已發布的檔案不可修改。設定檔的結構變更則修改 `settings/schema.py` 的版本，並在 `settings/upgrade.py` 加入升級步驟。設定檔在讀取時升級，通常下次儲存才寫回；升級會改到報表排程時，啟動時就寫回。

## 4. 安全設計

| 項目 | 做法 |
|---|---|
| 傳輸 | 預設 HTTPS，TLS 1.2 以上。沒有憑證時自動產生 |
| 登入 | 密碼以 argon2 雜湊。session 存在伺服器端，登出立即失效；登入有頻率限制 |
| 高風險操作 | 超過 10 分鐘沒有輸入密碼時，要重新輸入 |
| 寫入請求 | 登入以外都需要 CSRF 權杖 |
| 來源限制 | 不在允許清單內的位址，在 TLS 交握之前就中斷連線 |
| 機密值 | 設定檔只有服務帳號能讀。API 與畫面只回傳遮罩後的值；日誌、診斷資料與操作紀錄都不寫入 |
| 操作紀錄 | 所有變更與下載都會記錄，保留 400 天，程式裡沒有修改或刪除單筆的功能 |
| 執行權限 | 專用帳號，systemd 限制可寫入的目錄、可用的系統呼叫，沒有任何 capability |
| 相依套件 | 版本與雜湊都鎖定，CI 每次檢查已知弱點 |

設定檔與備份檔沒有加密，因為解密金鑰也只能放在同一台主機上。請以檔案權限與磁碟加密保護。

## 5. 開發環境

需要 Python 3.12、Node.js 22。產生 PDF 還需要繁體中文字型，例如 Noto Sans CJK。

```
python3.12 -m venv venv
venv/bin/pip install --require-hashes -r requirements.lock
venv/bin/pip install -r requirements-dev.txt
venv/bin/python -m playwright install chromium
npm ci --prefix web
npm --prefix web run build
```

沒有 PCE 時，可以用內建的示範 PCE，裡面有一家虛構公司的主機、流量與事件。在兩個終端機分別執行：

```
venv/bin/python scripts/demo_pce.py --port 8443                    # 第一個，保持執行
venv/bin/python -m illumio_ops serve --root /tmp/illumio-ops-dev   # 第二個
```

開啟 `https://127.0.0.1:5001/`，PCE 網址填 `http://127.0.0.1:8443`，組織 ID 填 `1`，API key 與 secret 任意填。

### 送出變更前

```
venv/bin/python -m ruff check illumio_ops tests scripts
venv/bin/python -m mypy --config-file mypy.ini
npm --prefix web run typecheck
npm --prefix web run build
venv/bin/python -m pytest tests -n auto --dist loadfile
```

改到 API 時，先執行 `PYTHON=venv/bin/python bash scripts/gen_contracts.sh`，再提交產生的檔案。

### 常見的修改

| 要做什麼 | 從哪裡開始 |
|---|---|
| 新增偵測器 | `domain/detectors.py` 或 `domain/anomaly.py` 寫判斷；`domain/values.py` 登記；`domain/alertpack.py` 加預設規則；`domain/guidance.py` 加處理建議 |
| 新增報表 | `services/reports/` 新增一個產生函式，在 `registry.py` 登記 |
| 新增設定 | `settings/schema.py` 加欄位並提高版本；`settings/upgrade.py` 加升級；`web/routes/` 與 `web/src/pages/` 加畫面 |
| 新增 SIEM 欄位 | `siem/contract.py` 與[SIEM 整合](4-siem.md)都要加。已經有的欄位不可改名 |
| 新增會寫入 PCE 的功能 | 只用寫入用 key，寫入前讓使用者確認內容，並在 `web/stepup.py` 決定要不要重新輸入密碼 |

### 文件

文件的表格由程式產生，改了規則、門檻、報表或預設值之後執行：

```
venv/bin/python scripts/gen_docs.py      # 更新表格與 API 參考
venv/bin/python scripts/docs_shots.py    # 畫面有改時，重拍截圖
venv/bin/python scripts/docs_pdf.py      # 產生 PDF 到 build/docs/
```

### 發版

1. 更新 `illumio_ops/__init__.py` 的版本與 `CHANGELOG.md`。
2. CI 通過後打上 `v<版本>` 標籤。
3. 執行 `PYTHON=venv/bin/python bash scripts/build_bundle.sh`，在 `dist/` 產生安裝套件與 SHA-256。在同一個環境重複打包同一個提交，結果完全相同。

## 6. PCE 的行為

以下是開發過程中在實際的 PCE（地端 25.2、26.2 與 SaaS）上測得的行為，多數在原廠文件裡沒有寫明。修改收集或寫入的程式之前請先看過。

### 流量

- **以 UTC 日彙總**：同一條連線一天一筆，連線次數是整天的總數。查詢時段只要碰到那一天，就會回傳整天的數字，所以查詢不可以跨越 UTC 午夜。大約兩週以前的資料會變成一週一筆。
- **會晚到**：從連線發生到查得到，中位數約 9 分鐘，最久約 18 分鐘。
- **超過上限不會報錯**：查詢上限是 20 萬筆，超過時只回傳一部分。要看 `matches_count` 是否達到上限，不能只看回傳幾筆。
- **判定有四種**：除了 allowed、potentially_blocked、blocked，還有 unknown。查詢時沒有列出 unknown，就會少掉 Idle 主機與網路設備回報的流量。
- **長連線的位元組是累計值**：狀態為 snapshot 的紀錄每 5 分鐘一筆，帶的是連線開始至今的總量，直接相加會放大數千倍。
- **同一條連線可能有多筆**：兩端的 VEN 各回報一筆；防火牆的 NetFlow 經 Flowlink 匯入時，還會再多出重複與方向相反的紀錄。用 `client_type` 分辨來源。
- **規則資訊只有重算後才有**：一般查詢不會告訴你是哪條規則允許的，要呼叫 `update_rules` 依 Draft 重算，才有 `rules` 等欄位。
- **Potentially Blocked 有兩種原因**：沒有規則允許，或已經有 Deny Rule 但主機還沒開始擋。後者會帶 `boundary_decision`。
- **條件的邏輯**：同一種 Label 之間是「或」，不同種類之間是「且」。`ip_address` 必須是字串，包成物件會回 406。

### API

- 清單類的 GET 最多回傳 500 筆，超過時不會報錯。帶篩選條件時，`X-Total-Count` 是篩選前的總數，不能用來判斷。超過時改用非同步方式（`Prefer: respond-async`），而且不可以帶 `max_results`。
- 兩種非同步機制的完成狀態不同：流量查詢是 `completed`，其他工作是 `done`。
- `/events` 超過上限時只回傳最新的，沒有分頁，所以要縮短時段再查一次。部分 SaaS 的回應時間超過 20 秒。
- `/health` 在 PCE 異常時仍然回 200，要看內容的 `status`。只看狀態碼時，用 `/node_available`。
- 日期參數要用完整的 ISO 時間，只給日期會回 406。
- 收到 429 時可以重試一次。POST 不可以由 HTTP 函式庫自動重試，否則可能重複執行。

### 政策

- 規則、IP List、服務等物件都有 Draft 與 Active 兩個版本。寫入只能寫 Draft，Provision 之後才生效。
- 優先順序：Override Deny ＞ Allow ＞ Deny。
- Provision 或還原 Draft 時一定要帶 `change_subset`。**還原時沒有帶，會把整個 PCE 上所有還沒 Provision 的變更都還原。**
- 把 Draft 改回原值，PCE 仍會視為有變更；要用還原才會消失。
- Ruleset 的多個 scope 之間是「或」，同一個 scope 裡的 Label 之間是「且」。

### Rule Hit Count

- 需要 SaaS 24.2.0、地端 23.5.10、VEN 23.2.30 以上，資料保留 90 天。
- 只計算已 Provision 的規則。
- 命中次數不等於連線數：兩端都有 VEN 時各算一次，規則重疊時每一條都算。
- 只有 PCE Owner 可以開啟與產生報表。SaaS 不允許透過 API 開啟。
