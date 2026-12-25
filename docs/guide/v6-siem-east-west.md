---
title: v6 SIEM 轉送與東西向分析指引
last_verified: 2026-12-15
verified_against:
  - illumio_ops/domain/alerting.py
  - illumio_ops/siem/formatters/ops.py
  - illumio_ops/siem/formatters/cef_pce.py
  - illumio_ops/services/siem/sources.py
  - illumio_ops/services/siem/dispatch.py
---

# v6 SIEM 轉送與東西向分析指引

給已經有 SIEM 的客戶：illumio-ops v6 送什麼、不送什麼，以及怎麼在 SIEM 裡用這些事件看東西向（主機之間）的連線與橫向移動。

## 1. 送什麼、不送什麼

```
PCE ──API──> illumio-ops v6 ──syslog / TLS / Splunk HEC──> 你的 SIEM
              │
              ├─ 稽核事件            PCE 原樣（可選與 PCE 原生 syslog 相同的 CEF）
              ├─ 偵測與告警          本產品的橫向移動偵測、竄改等，每則一筆
              └─ 新連線（選用）      每個「來源 → 目的 × port」在基準期內首次出現時一筆
```

**不送流量紀錄。** PCE API 給的流量是「整天累計」的值：同一條連線的連線次數與位元組在一天內一直變大。把它當成 log 送進 SIEM，SIEM 會一筆一筆加總，數字變成實際的好幾倍。要原始流量的客戶：

- 地端 PCE：在 PCE 設定原生 syslog 轉送（`flow_summary`，每台 VEN 每個取樣區間一筆）。
- SaaS：PCE 的 S3 匯出。

illumio-ops 送的「新連線」事件**不帶連線次數或位元組**，只說「這條連線首次出現了」，SIEM 不會重複加總。

### 三種收集模式下會送出什麼

| 來源 | 輕量（預設） | 告警 | 完整 |
|---|---|---|---|
| 稽核事件 | 照常 | 照常 | 照常 |
| 告警 | 只有事件告警 | 全部 | 全部 |
| 偵測 | 不會產生 | 有 | 有 |
| 新連線 | 不會產生 | 基準期滿後 | 基準期滿後 |

單一連線的偵測如果只有網路設備（NetFlow）回報，會先等 15 分鐘，確認不是另一條連線的回程才送出；確認是回程的不送。偵測依序送出，所以排在它後面的偵測也會晚到。

輕量模式下，SIEM 頁對「偵測」「新連線」寫「需要告警或完整模式」，不會顯示成正常但 0 筆。新連線要等本機累積滿基準期（預設 30 天，在「系統 › 模式與資料來源」頁可改）才開始送：在那之前「首次出現」不成立。

## 2. 事件欄位

### CEF（`cef`、`syslog_cef`；`cef_pce` 系列的非稽核事件也是這個）

標頭的設備一律是 `Illumio|illumio-ops|<版本>`；只有轉送的稽核事件在 `cef_pce` 格式下標成 PCE（為了讓為 PCE 原生 syslog 寫的規則直接比對）。

| 欄位 | 內容 |
|---|---|
| Signature ID | `detection.<偵測器>`、`detection_update.<偵測器>`、`alert.<規則型別>`、`new_connection.<判定>`。不隨顯示語言改變：規則請比對這個，不要比對名稱或 `msg` |
| 嚴重度 | low 3、medium 5、high 8、critical 10（新連線為 1） |
| `rt` | 事件發生時間，epoch 毫秒（不帶時區：Graylog 7.1 會整行丟棄帶 `+0000` 的 rt） |
| `externalId` | `<種類>:<編號>`，重送時相同，可用來排除重複 |
| `cat` | `illumio_ops_detection`、`illumio_ops_detection_update`、`illumio_ops_alert`、`illumio_ops_new_connection` |
| `msg` | 一句話說明（顯示語言） |
| `src` / `shost` | 來源 IP／主機名稱。有多個來源時省略，位址在 `cs5` 的 `source_ips`（最多 50 個，總數在 `source_count`）。與主機無關的事件告警（例如 API 驗證失敗）放的是送出請求的位址，帳號、API key 的 ID 與呼叫的端點在 `cs5` 的 `callers` |
| `dst` / `dhost` | 目的 IP／主機名稱。有多個目的時省略，位址在 `cs5` 的 `target_ips`、總數在 `target_count` |
| `suser` | 相關帳號，或做這項變更的人（只有一個時） |
| `sproc` | 發起連線的程式 |
| `dpt` / `proto` | port／協定（tcp、udp、icmp） |
| `act` | 判定：allowed、potentially_blocked、blocked、unknown |
| `start` / `end` | 首次／最後觀察時間，epoch 毫秒 |
| `dvchost` | 所屬 PCE |
| `cs1`／`cs2` | 來源／目的 labels（JSON） |
| `cs3`／`cs4` | 來源／目的 Workload href |
| `cs5` | 其他事實（JSON，例如偵測次數、目標清單）。告警有 `rule_id` 與 `rule_key`（內建規則的固定代號） |
| `cs6` | `true` 表示 `cs5` 太長，有項目沒放進來（`facts_truncated`） |
| `flexString1` | 這一筆有哪些欄位太長被縮短（`truncated_fields`） |
| `flexString2` | 在本產品開啟這一筆的網址（`product_link`）；「報表 › 設定」填了對外網址才有 |

值依 CEF 規格跳脫 `\` 與 `=`：值裡的 ` act=blocked` 不會被當成另一個欄位。控制字元換成 `�`，不會把一筆切成兩行。

每個欄位都有長度上限：名稱 512 字、一般文字 1,023 字、`cs1` 到 `cs5` 各 3,995 字。JSON 欄位太長時整項省略，留下的一定是完整 JSON。每一筆送出前會用另一支解析器讀回來檢查；不合格的進 DLQ 並寫明原因，不會送出。

偵測首次出現時送一筆（`detection`）。之後嚴重度升高時另送一筆 `detection_update`，嚴重度是新的，`cs5` 的 `detection` 指回原來那筆的 `externalId`、`severity_from` 是原本的嚴重度。計算偵測數量時只算 `cat=illumio_ops_detection`。

### 轉送的 PCE 稽核事件（CEF）

鍵與順序沿用 PCE 原生 syslog：標頭的 Signature ID 是 `<event_type>.<status>`（PCE 沒給 status 時只有 `<event_type>`，段數會少一段），`outcome` 是 status（success、failure），`cs1` 是事件 href，`cs2` 是 resource_changes（JSON）。

動作不必從 Signature ID 切出來：`cef`、`syslog_cef` 格式的稽核事件在整行最後多一個 `act`（CEF 的 deviceAction），值是 event_type 第一個 `.` 之後的部分，例如 `system_task.inactive_ven_cleanup` 的 `act=inactive_ven_cleanup`、`user.sign_in` 的 `act=sign_in`。放在最後，原有每個鍵的位置都不變。

本產品自己的事件（偵測、告警、新連線）的 `act` 是流量判定（allowed、blocked 等）；兩者以 `cat` 區分（稽核事件是 `audit_events`）。依 `act` 分組統計時請先篩選 `cat`。

`cef_pce` 格式逐欄比照 PCE 自己送出的行，不加 `act`。CEF 的延伸欄位是 `鍵=值`，請依鍵名解析，不要依位置：值是空的鍵會省略（例如沒有 API 呼叫的事件沒有 `request`），後面的鍵就會往前移。

### JSON（`json`、`syslog_json`、Splunk HEC）

一行一個物件、省略空值：`source`（固定 `illumio-ops`）、`kind`、`id`、`external_id`、`time`（ISO 8601 UTC）、`signature`、`name`、`severity`、`summary`、`src_ip`／`src_host`／`src_href`／`src_labels`、`dst_*`、`port`、`proto`、`decision`、`user`、`process_name`、`link`、`first_seen`、`last_seen`、`facts`、`pce_fqdn`、`truncated_fields`。意義與上表相同；`facts` 上限 16,000 字。

### 送達語意

至少送達一次：送出後、記錄進度前若服務中斷，那一批會再送一次。用 `externalId`（JSON 的 `external_id`）排除重複。目的地連不上時停在原處，下一輪從同一筆繼續；同一筆連續失敗達「重試次數」後會試送後面幾筆：後面的送得出去，才把這一筆移入 DLQ，不會卡住整個目的地。
HEC token 失效等整個目的地都拒收的情況，資料留在原處等修正，不進 DLQ。持續 30 分鐘送不出去時，系統規則「SIEM 轉送落後或中斷」會告警。

## 3. 在 SIEM 裡看東西向

### 新出現的管理連線

管理 port（SSH 22、RDP 3389、SMB 445、WinRM 5985/5986、RPC 135）首次出現的連線，是橫向移動最直接的線索：

- Graylog：`cat:illumio_ops_new_connection AND dpt:(22 OR 3389 OR 445 OR 5985 OR 5986 OR 135)`
- Splunk（HEC，JSON）：`sourcetype=illumio_ops kind=new_connection port IN (22,3389,445,5985,5986,135) | stats count by src_host, dst_host, port, decision`

### 一台主機短時間連到很多主機

本產品的管理 port 扇出偵測已經算好；在 SIEM 裡可以再按來源彙總新連線看趨勢：

- Splunk：`sourcetype=illumio_ops kind=new_connection | bin _time span=1h | stats dc(dst_host) as targets by _time, src_host | where targets >= 10`

### 跨環境的連線

labels 在 `cs1`／`cs2`（JSON 的 `src_labels`／`dst_labels`）。例如 dev → prod：

- Splunk：`sourcetype=illumio_ops kind=new_connection src_labels.env=dev dst_labels.env=prod`

### 把偵測和 PCE 的 audit 對起來

偵測主機上近期的竄改或 VEN 事件：VEN 產生的稽核事件（例如 `agent.tampering`）在 CEF 的 `duser` 是主機名稱，可以和偵測的 `shost` 對起來；Workload href 在偵測的 `cs3` 與稽核事件 `cs4`（notifications JSON）裡。

### 產品自己的操作紀錄

目的地勾選「操作紀錄」後，誰登入（含失敗）、改了什麼設定、對 PCE 做了什麼都會送出：`kind` 是 `operation`，Signature ID 是 `operation.<操作>`（例如 `operation.auth.login`、`operation.alert_rules.update`、`operation.quarantine.apply`），`suser` 是帳號，`src` 是來源位址，`act` 是結果（`done`、`refused`、`failed`），`cs5` 的 `changes` 是改變前後的值（密碼與金鑰只寫已變更）。建議至少對這幾種建規則：

- 登入失敗：`cat:illumio_ops_operation AND event_class_id:operation.auth.login AND act:refused`
- 告警規則、通知通道或 SIEM 設定被改：`operation.alert_rules.*`、`operation.system.channels.update`、`operation.siem.settings.update`

### 確認 SIEM 真的收到

「已送出」是交給對方了，不代表對方有解析或留下。從 SIEM 匯出一段期間收到的紀錄（每行含 `externalId` 或 `event_href` 即可，任何格式），在安裝主機執行：

```
sudo -u illumio-ops env PYTHONPATH=/opt/illumio-ops /opt/illumio-ops/python/bin/python3 -m illumio_ops.crosscheck \
  siem --received received.txt --days 7 --out /tmp/siem-check
```

結果逐種列出送了幾筆、收到幾筆、少了哪些。Graylog 可用原始碼裡的 `scripts/received_from_graylog.py` 匯出。

## 4. 注意

- labels 是流量發生當時的 labels（新連線事件記錄的是那時的 label set）。
- 新連線在記錄後 15 分鐘才送：NetFlow 等設備會把回程也回報成一條連線，要等另一半到了才分得出方向。
- 新連線只看 port 小於 49152 的服務（動態 port 是用戶端或 RPC 端點，不是新服務）。
- 「排除公網位址」（預設勾選）：任一端是公網位址或多播位址（送給一群設備，不是一台主機）、且不是 PCE 上 Workload 的新連線不送，只留東西向；網際網路對防火牆公網位址的掃描不會灌進 SIEM。主機本身用公網位址編號的環境，PCE 上有 Workload 的那一端仍算內部。要看南北向的新連線就取消勾選。
- 偵測照常評估所有連線，橫向移動頁看得到網際網路來源與連到外部的偵測。橫向移動告警規則的「排除」預設勾選「公網位址」：所有來源都是公網位址，或所有目標都是公網位址的偵測不發告警（不是 Workload 的多播位址也算在內），所以也不會以告警送進 SIEM。「排除」還可以加 Label、位址或網段，以及 PCE 上的 IP List（每次清冊同步時一併更新；PCE 上已刪除的 IP List 不再符合任何位址；某次讀取失敗時，到下次讀到之前 IP List 暫不符合任何位址，寧可多發告警）。送到 SIEM 的「偵測」來源不套用告警規則，所有偵測都會送。
- 「遮罩個人資料」開啟時：稽核事件的管理者郵件地址、來源位址、變更內容文字，以及偵測與告警裡的帳號都換成 `[REDACTED]`；主機與 Workload 的位址保留。
- DLQ 的訊息保留送出當時的格式；目的地之後改了遮罩、主機、port 或格式，那些訊息不會重送到新設定。
