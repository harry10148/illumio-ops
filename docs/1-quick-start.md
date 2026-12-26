# 快速開始

從空的 Linux 主機到收到第一則通知，約 30 分鐘。更完整的說明見[安裝與維運](2-operations.md)。

## 準備

| 項目 | 需要什麼 |
|---|---|
| 主機 | Linux x86_64：RHEL／Rocky 8 以上、Ubuntu 20.04 以上或 Debian 11 以上。2 vCPU、2 GB 記憶體、20 GB 磁碟就能以輕量模式管理 1,000 台以內 |
| 權限 | 可以使用 `sudo` |
| 網路 | 主機連得到 PCE（通常是 8443 或 443），你的電腦連得到主機的 5001 |
| PCE API key | 一把唯讀的 key，取得方式見下方 |
| 通知 | 郵件伺服器的位址，或 LINE、Telegram、Teams 的權杖或網址 |

主機不需要連上網際網路，安裝套件已包含所有元件。只有使用 LINE、Telegram 或 Teams 通知時才需要連外。

**取得 PCE API key**

1. 在 PCE 主控台開啟 **Access › Service Accounts**，按 **Add**。
2. 角色選 **Global Viewer**（部分版本顯示為 Viewer 或 Global Read Only）。
3. 儲存後會顯示 Authentication Username 與 Secret。**Secret 只顯示這一次**，請先存好。

**組織 ID**：地端 PCE 通常是 `1`。SaaS 請向 PCE 管理者確認。

## 1. 安裝

```
sha256sum -c illumio-ops-<版本>-offline-linux-x86_64.tar.gz.sha256
tar xzf illumio-ops-<版本>-offline-linux-x86_64.tar.gz
cd illumio-ops-<版本>
./preflight.sh
sudo ./install.sh
sudo systemctl enable --now illumio-ops
```

`preflight.sh` 只檢查、不修改。有 `FAIL` 時，先處理再安裝。

## 2. 登入並改密碼

用瀏覽器開啟 `https://<主機>:5001/`。第一次會出現憑證警告，因為用的是自動產生的憑證，選擇繼續即可。

- 帳號 `illumio`，密碼 `illumio`。
- 登入後立刻到「系統 › 安全」變更密碼，至少 12 個字元。

## 3. 接上 PCE

到「系統 › PCE 連線」選擇部署型態（地端或 SaaS），填入 PCE 網址（要含 port，例如 `https://pce.example.com:8443`）、組織 ID、API key 與 API secret，按「儲存」，再按「測試連線」，列出的檢查都要顯示「正常」。

接上後會自動讀取主機清冊與最近 30 天的事件，不必等它完成就能進行下一步。幾分鐘後到「VEN 總覽」確認主機有出現：連線測試不會檢查組織 ID，組織 ID 填錯時，這裡會是空的。

## 4. 設定通知

到「告警規則與通知 › 通知通道」：

1. 選一個通道，勾選「送告警到這裡」，展開「設定與測試」填寫內容。
2. 按「送出測試」，確認真的收到。
3. 按「儲存」。

接著到「報表 › 設定」，填入這個網頁的網址，例如 `https://illumio-ops.example.com:5001`。填了之後，通知與報表郵件才會附上連回 illumio-ops 的連結。

內建的告警規則已經在執行，不必另外設定。

## 5. 決定收集模式

新安裝預設是**輕量模式**，只在本機保存事件與主機清冊。要偵測橫向移動，需要持續收集流量：

| 你的需求 | 選擇 | 主機需求（1,000 台以內） |
|---|---|---|
| 監看 PCE 事件，偶爾產生報表 | 輕量 | 2 vCPU、2 GB、20 GB |
| 橫向移動與異常偵測 | 告警 | 2 vCPU、4 GB、25 GB |
| 以上全部，並能調查一個月內的流量 | 完整 | 4 vCPU、8 GB、60 GB |

在「系統 › 模式與資料來源」切換。改成告警或完整模式後，要累積約 30 天的歷史，才能判斷哪些是「新的」連線；完整模式會從 PCE 讀回過去 30 天的流量，所以能更早開始。

## 6. 每週收一份報表

報表用郵件寄送，所以要先啟用郵件通道。接著到「報表 › 範本」，在〈每週總覽〉按「排程寄送」，選時間，勾選「寄送報表」並填收件者。這份報表第一頁就寫出最該先做的事，適合轉給主管。

## 接下來

- 每天怎麼看告警、怎麼處理：[使用手冊](3-user-guide.md)
- 設定每天自動備份：[安裝與維運](2-operations.md)的「備份與還原」
- 把告警送到 SIEM：[SIEM 整合](4-siem.md)
