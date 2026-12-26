# illumio-ops

illumio-ops 是 **Illumio Core** 的輔助工具，專長是發現**橫向移動**。它透過 REST API 取得 PCE 的資料，不必在受管主機上安裝任何東西，以單一服務執行，用瀏覽器操作。

```
                                                 ┌─> 通知：郵件、LINE、Telegram、Teams、Webhook
  PCE ──── REST API ────> illumio-ops─────────── ┼─> 報表：HTML 與 Excel，可排程寄送
（流量、事件、清冊）   （一台 Linux 主機）       └─> SIEM：syslog、TLS、Splunk HEC
```

**能做什麼**

- **告警**：PCE 事件、可疑連線與產品自身狀況，內建的告警都附上建議處置。內建規則安裝後就會執行。
- **偵測**：管理 port 扇出、新的管理連線、跳板鏈、跨環境連線，以及允許流量中的異常。
- **調查**：依主機、帳號、程式、port 查詢流量與事件，一路追到是哪條連線。
- **報表**：每週總覽、安全風險、VEN 狀態、規則使用等，寫明最該先做的事。
- **自動化**：隔離主機，或依時間啟用、停用 PCE 上的規則。這兩項要另外設定寫入用 key 才能使用。

使用唯讀的 key 就能收集、偵測、告警與產生報表，不會更動 PCE。隔離、規則排程、要求 VEN 加快回報、開啟 Rule Hit Count 這四項會寫入 PCE，要另外設定寫入用 key 才能使用。

## 文件

| 文件 | 內容 |
|---|---|
| [快速開始](docs/1-quick-start.md) | 從安裝到收到第一則通知，約 30 分鐘 |
| [安裝與維運](docs/2-operations.md) | 硬體需求、安裝、升級、備份還原、疑難排解、移除 |
| [使用手冊](docs/3-user-guide.md) | 日常怎麼用：處理告警、調查、報表、調整通知；附全部告警的處理方式 |
| [SIEM 整合](docs/4-siem.md) | 送什麼、欄位說明、查詢範例 |
| [架構與開發](docs/5-architecture.md) | 內部怎麼運作、怎麼修改與測試、PCE 的行為 |
| [API 參考](docs/api-reference.md) | 網頁介面使用的每一個 API 操作 |

安裝套件的 `docs/` 目錄附有以上文件的 PDF。各版本的變更見 [CHANGELOG.md](CHANGELOG.md)。
