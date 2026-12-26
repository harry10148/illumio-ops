# SIEM 整合

給負責 SIEM 的人：illumio-ops 會送什麼、欄位是什麼意思、怎麼查詢。

## 1. 送什麼

```
PCE ──API──> illumio-ops ──syslog／TLS／Splunk HEC──> SIEM
                │
                ├─ 稽核事件     PCE 上誰做了什麼
                ├─ 偵測與告警   illumio-ops 判斷出來的可疑連線與狀況
                ├─ 新連線       基準期內首次出現的連線，每一種組合送一次（選用）
                └─ 操作紀錄     誰登入 illumio-ops、改了什麼
```

| 來源 | 輕量模式 | 告警或完整模式 |
|---|---|---|
| 稽核事件 | ✓ | ✓ |
| 告警 | PCE 事件與系統狀況 | 全部 |
| 偵測 | — | ✓ |
| 新連線 | — | 基準期滿之後才開始 |
| 操作紀錄 | ✓ | ✓ |

只送設為「通知」的告警規則；設為「只記錄」的不送。維護時段與通道門檻不影響 SIEM。

**不送流量紀錄。** PCE API 給的是整天累計的數字，同一條連線的次數會一直增加，SIEM 逐筆加總後會變成實際的好幾倍。需要原始流量時，地端 PCE 請設定原生 syslog，SaaS 請用 S3 匯出。

## 2. 設定

到「SIEM 轉送」：

1. 按「新增目的地」，選傳輸方式與格式，填主機與 port。
2. 在「要送的內容」勾選來源。偵測與告警是同一個選項。
3. 按「送一筆測試」，到 SIEM 找「illumio-ops 測試」。
4. 勾選「開啟 SIEM 轉送」並儲存。

| 選項 | 建議 |
|---|---|
| 傳輸方式 | 優先選 TLS 或 Splunk HEC。UDP 沒有確認機制，網路不穩時會遺失 |
| 格式 | Splunk 用 JSON；其他 SIEM 用 CEF。已經有為 PCE 原生 syslog 寫的規則時，選「與 PCE 原生相同」 |
| 遮罩個人資料 | 把郵件地址、帳號與來源位址換成 `[REDACTED]`，主機位址會保留 |
| 排除公網位址 | 新連線只送內部之間的，預設開啟。避免網際網路的掃描灌進 SIEM |

第一次開啟時從當下開始送，不會補送以前的資料。

## 3. 送達與重送

- **至少送達一次**：服務在送出途中停止時，那一批會重送。用 `externalId`（JSON 為 `external_id`）排除重複。
- 目的地連不上時會停在原處等待，恢復後接著送。中斷超過 30 分鐘會告警。
- 只有某一筆一直被拒收時，會移到 DLQ，讓後面的繼續送。DLQ 在「SIEM 轉送」頁可以檢視、重送或清除。
- 偵測中只由網路設備回報的連線，會先等 15 分鐘確認方向，新連線也是，所以會晚一點送到。

「已送出」只代表目的地收下了。要確認 SIEM 真的留下，從 SIEM 匯出一段期間的紀錄，再到主機上比對：

```
sudo -u illumio-ops env PYTHONPATH=/opt/illumio-ops /opt/illumio-ops/python/bin/python3 -m illumio_ops.crosscheck \
  siem --received received.txt --days 7 --out /tmp/siem-check
```

結果會逐種列出送了幾筆、收到幾筆、少了哪些。

## 4. 查詢範例

**哪些主機最近開始用管理 port**

```
Graylog  cat:illumio_ops_new_connection AND dpt:(22 OR 3389 OR 445 OR 5985 OR 5986 OR 135)
Splunk   sourcetype=illumio_ops kind=new_connection port IN (22,3389,445,5985,5986,135)
         | stats count by src_host, dst_host, port, decision
```

**一台主機在一小時內開始連到很多台**

```
Splunk   sourcetype=illumio_ops kind=new_connection
         | bin _time span=1h | stats dc(dst_host) as targets by _time, src_host | where targets >= 10
```

**從開發環境連到正式環境**

```
Splunk   sourcetype=illumio_ops kind=new_connection src_labels.env=Development dst_labels.env=Production
```

**高嚴重度的偵測與告警**

```
Splunk   sourcetype=illumio_ops kind IN (detection, alert) severity IN (high, critical)
         | table _time, kind, severity, summary, src_host, dst_host, link
```

**illumio-ops 登入失敗**

```
Graylog  cat:illumio_ops_operation AND event_class_id:operation.auth.login AND act:refused
```

建議至少建立這三項監控：高嚴重度的偵測、登入失敗，以及告警規則、通知通道或 SIEM 設定被修改（`operation.alert_rules.*`、`operation.system.channels.update`、`operation.siem.settings.update`）。

## 5. 欄位：illumio-ops 自己的事件

寫規則時請比對 **Signature ID** 與 `cat`，不要比對名稱或 `msg`，因為文字會隨顯示語言改變。

| 種類 | `cat`（CEF） | `kind`（JSON） | Signature ID |
|---|---|---|---|
| 偵測 | `illumio_ops_detection` | `detection` | `detection.<偵測器>` |
| 偵測升級 | `illumio_ops_detection_update` | `detection_update` | `detection_update.<偵測器>` |
| 告警 | `illumio_ops_alert` | `alert` | `alert.<規則型別>` |
| 新連線 | `illumio_ops_new_connection` | `new_connection` | `new_connection.<判定>` |
| 操作紀錄 | `illumio_ops_operation` | `operation` | `operation.<操作>` |

### CEF

標頭固定為 `Illumio|illumio-ops|<版本>`。嚴重度：低 3、中 5、高 8、嚴重 10，新連線為 1。

| 欄位 | 內容 |
|---|---|
| `rt` | 發生時間（epoch 毫秒） |
| `externalId` | `<種類>:<編號>`，重送時相同 |
| `cat` | 種類，見上表 |
| `msg` | 一句話說明 |
| `src`、`shost` | 來源 IP 與主機名稱。有多個來源時省略，清單在 `cs5` |
| `dst`、`dhost` | 目的 IP 與主機名稱。有多個目的時省略，清單在 `cs5` |
| `dpt`、`proto` | port 與協定 |
| `act` | 流量的判定：`allowed`、`potentially_blocked`、`blocked`、`unknown`。操作紀錄是結果：`done`、`refused`、`failed` |
| `suser` | 相關帳號 |
| `sproc` | 發起連線的程式 |
| `start`、`end` | 首次與最後出現的時間 |
| `dvchost` | 所屬的 PCE |
| `cs1`、`cs2` | 來源與目的的 Label（JSON） |
| `cs3`、`cs4` | 來源與目的的 Workload href |
| `cs5` | 其他資料（JSON），例如偵測到的主機清單、告警規則代號 `rule_key`、操作前後的值 |
| `cs6` | `true` 表示 `cs5` 太長，有項目沒放進來 |
| `flexString1` | 哪些欄位因為太長而縮短 |
| `flexString2` | 在 illumio-ops 開啟這一筆的網址 |

### JSON 與 Splunk HEC

一行一個物件，沒有值的欄位會省略。

| 欄位 | 內容 |
|---|---|
| `source` | 固定為 `illumio-ops` |
| `kind`、`id`、`external_id`、`signature` | 種類、編號、不重複的識別碼、Signature ID |
| `time` | 發生時間（ISO 8601，UTC） |
| `name`、`severity`、`summary` | 名稱、嚴重度、一句話說明 |
| `src_ip`、`src_host`、`src_href`、`src_labels` | 來源。目的端為 `dst_ip`、`dst_host`、`dst_href`、`dst_labels` |
| `port`、`proto`、`decision` | port、協定、判定 |
| `user`、`process_name` | 帳號、程式 |
| `first_seen`、`last_seen` | 首次與最後出現的時間 |
| `facts` | 其他資料 |
| `link` | 在 illumio-ops 開啟這一筆的網址 |
| `pce_fqdn` | 所屬的 PCE |
| `truncated_fields` | 哪些欄位因為太長而縮短 |

### 長度與特殊字元

- 名稱最多 512 字，一般文字 1,023 字，`cs1` 到 `cs5` 各 3,995 字，`facts` 16,000 字。
- JSON 欄位太長時會省略整個項目，留下的一定是完整的 JSON。
- 換行與控制字元會被替換，`\` 與 `=` 依 CEF 規格跳脫。
- 每一筆在送出前都會重新解析檢查，不合格的不會送出，會進 DLQ 並寫明原因。

### 嚴重度提高時

偵測首次出現時送一筆 `detection`。之後嚴重度提高，會另送一筆 `detection_update`，`cs5` 的 `detection` 指回原來那一筆。統計偵測數量時，只計算 `detection`。

## 6. 欄位：PCE 稽核事件

欄位與順序沿用 PCE 原生 syslog：

- Signature ID 是 `<event_type>.<status>`，例如 `user.sign_in.success`。PCE 沒有給 status 時，只有 `<event_type>`。
- `cat` 是 `audit_events`，`outcome` 是結果，`cs1` 是事件 href，`cs2` 是變更內容（JSON）。
- `cef`、`syslog_cef` 格式另外在最後加上 `act`，內容是動作名稱，例如 `sign_in`，方便分組統計。「與 PCE 原生相同」的格式不加。
- 依 `act` 統計時請先篩選 `cat`，因為 illumio-ops 自己的事件也用 `act` 表示判定。
- 請依欄位名稱解析，不要依位置。沒有值的欄位會省略。
