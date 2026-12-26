"""Fill in what the documents take from the program, so that they cannot drift from it.

    python scripts/gen_docs.py      (tests/gates/test_docs.py fails when a page is stale)

A page marks where a table goes with `<!-- gen:NAME -->` and `<!-- /gen:NAME -->`; everything between the two is written
here, from the program's own definitions and its Traditional Chinese words. docs/api-reference.md is written whole.
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from illumio_ops.domain.alertpack import HIGH_BLOCKED, best_practice_rules
from illumio_ops.domain.alertrules import EventRule, LateralRule, SystemRule
from illumio_ops.domain.guidance import (
    DETECTOR_GUIDE_KEYS,
    EVENT_GUIDE,
    SYSTEM_GUIDE_KEYS,
)
from illumio_ops.domain.values import DetectorKind, ThresholdType
from illumio_ops.jobs.scheduler import job_intervals
from illumio_ops.services.operator_log import ACTION_KEYS
from illumio_ops.services.reports.registry import MERGED_INTO, RETIRED, specs
from illumio_ops.settings.schema import Settings, default_settings
from illumio_ops.web.app import PASSWORD_CHANGE_OPS, PUBLIC_OPS
from illumio_ops.web.contract import REGISTRY
from illumio_ops.web.stepup import ASK_AGAIN

DOCS = REPO / "docs"
API = DOCS / "api-reference.md"
ZH: Mapping[str, str] = json.loads((REPO / "illumio_ops" / "i18n" / "zh_TW.json").read_text(encoding="utf-8"))
SEVERITY = {k: ZH[f"severity_{k}"] for k in ("critical", "high", "medium", "low")}
# The guidance of a detector ends with where to mark it as known: the manual says that once, not twenty times.
_KNOWN = re.compile(r"若確認是正常行為，用\{where\}.*$")


def _settings() -> Settings:
    """The defaults of a new installation; the two required values only have to look like what they are."""
    return default_settings(password_hash="$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA", secret_key="0" * 64)


def table(head: Iterable[str], rows: Iterable[Iterable[str]]) -> str:
    names = list(head)
    lines = [f"| {' | '.join(names)} |", "|" + "---|" * len(names)]
    lines += [f"| {' | '.join(str(c).replace('|', chr(92) + '|').replace(chr(10), ' ') for c in r)} |" for r in rows]
    return "\n".join(lines)


def _guide(key: str) -> str:
    return _KNOWN.sub("", ZH[key])


def _when(rule: EventRule) -> str:
    status = "，只算失敗" if rule.status == "failure" else ""
    often = "每次發生" if rule.threshold is ThresholdType.IMMEDIATE else f"{rule.window_minutes} 分鐘內 {rule.threshold_count} 次"
    return f"{often}{status}；{rule.cooldown_minutes} 分鐘內不重複"


def event_rules() -> str:
    rows = []
    for r in best_practice_rules(notify_new_defaults=True):
        if isinstance(r, EventRule) and r.pack_key:
            guides = dict.fromkeys(EVENT_GUIDE[t] for t in r.event_types if t in EVENT_GUIDE)
            rows.append((f"**{ZH[r.pack_key]}**", SEVERITY[r.severity.value] if r.severity else "依事件", _when(r),
                         " ".join(_guide(g) for g in guides)))
    return table(("規則", "嚴重度", "什麼時候告警", "怎麼處理"), rows)


def system_rules() -> str:
    rows = [(f"**{ZH[r.pack_key]}**", SEVERITY[r.severity.value], ZH[f"scn_sys_{r.check.value}"], _guide(SYSTEM_GUIDE_KEYS[r.check]))
            for r in best_practice_rules(notify_new_defaults=True) if isinstance(r, SystemRule) and r.pack_key and r.severity]
    return table(("規則", "嚴重度", "什麼時候告警", "怎麼處理"), rows)


def detectors() -> str:
    ruled = {d for r in best_practice_rules(notify_new_defaults=True) if isinstance(r, LateralRule) for d in r.detectors}
    rows = []
    for kind in DetectorKind:
        name = f"**{ZH[f'detector_name_{kind.value}']}**" + ("" if kind in ruled else "（沒有告警規則，只列在「偵測」頁）")
        rows.append((name, ZH[f"scn_det_{kind.value}"], _guide(DETECTOR_GUIDE_KEYS[kind])))
    return table(("偵測", "怎麼判斷", "怎麼處理"), rows)


# The words of System › Lateral movement settings, and the setting each is about.
_THRESHOLDS = (
    ("det_fanout_targets", "fanout_targets"), ("det_fanout_window", "fanout_window_minutes"),
    ("det_account_targets", "account_fanout_targets"), ("det_account_window", "account_fanout_window_minutes"),
    ("det_chain_window", "chain_window_minutes"), ("det_blocked_targets", "blocked_targets"),
    ("det_blocked_window", "blocked_window_minutes"), ("det_blocked_factor", "blocked_surge_factor"),
    ("det_precursor_hours", "precursor_hours"), ("det_peer_min_group", "peer_min_group"),
    ("det_volume_factor", "volume_surge_factor"), ("det_volume_min_connections", "volume_min_connections"),
    ("det_volume_min_mb", "volume_min_mb"), ("det_directory_min_connections", "directory_min_connections"),
    ("det_directory_min_sources", "directory_min_sources"), ("det_directory_followup", "directory_followup_minutes"),
    ("det_account_history", "account_history_days"), ("det_process_history", "process_history_days"),
    ("det_quiet_days", "quiet_days"), ("det_quiet_min_connections", "quiet_min_connections"),
    ("det_staging_min_sources", "staging_min_sources"), ("det_staging_min_mb", "staging_min_mb"),
    ("det_off_hours_min_connections", "off_hours_min_connections"), ("det_off_hours_min_days", "off_hours_min_days"))


def thresholds() -> str:
    d = _settings().lateral.detectors
    return table(("門檻", "預設值"), ((ZH[key], f"{getattr(d, name):,g}") for key, name in _THRESHOLDS))


def high_blocked() -> str:
    r = next(x for x in best_practice_rules(notify_new_defaults=True) if x.pack_key == HIGH_BLOCKED)
    assert r.type == "traffic" and r.severity
    return table(("規則", "嚴重度", "什麼時候告警", "怎麼處理"), [
        (f"**{ZH[HIGH_BLOCKED]}**", SEVERITY[r.severity.value], f"{r.window_minutes} 分鐘內新增 {r.threshold_connections} 條以上被擋下的連線",
         _guide("guide_high_blocked"))])


def _report_name(kind: str) -> str:
    return ZH[f"rpt_title_{kind}"]


def reports() -> str:
    return table(("報表", "回答什麼"), ((f"〈{_report_name(k.value)}〉", ZH[f"gui_reports_desc_{k.value}"]) for k in specs()))


def retention() -> str:
    s = _settings()
    c = s.collection
    return table(("資料", "預設保留"), (
        ("流量（逐筆）", f"{c.retention.flow_days} 天（告警模式 8 天；輕量模式不保留）"),
        ("流量每日彙總", f"{c.retention.rollup_days} 天（告警模式 8 天）"), ("PCE 事件", f"{c.retention.event_days} 天"),
        ("已見連線記憶（基準期）", f"{c.retention.baseline_days} 天"), ("告警紀錄", f"{s.alerts.retention_days} 天"),
        ("報表檔案", f"{s.reports.retention_days} 天"), ("SIEM 的 DLQ", f"{s.siem.dlq_retention_days} 天"),
        ("每日封存檔", "預設不開啟；開啟後永久保留"), ("操作紀錄", "400 天，不能修改")))


def _every(seconds: int) -> str:
    if seconds >= 86400:
        return "每天"
    if seconds >= 3600:
        return f"每 {seconds // 3600} 小時"
    return f"每 {seconds // 60} 分鐘" if seconds >= 60 else f"每 {seconds} 秒"


def jobs() -> str:
    return table(("工作", "多久一次"), ((ZH[f"job_name_{k}"], _every(v)) for k, v in job_intervals(_settings()).items()))


def ask_again() -> str:
    return "、".join(ZH[ACTION_KEYS[op]] for op in sorted(ASK_AGAIN)) + "。"


def api_reference() -> str:
    def ids(ops: Iterable[str]) -> str:
        return "、".join(f"`{o}`" for o in sorted(ops))

    out = [f"""# API 參考

給要整合或維護的工程師：網頁介面使用的每一個 API 操作。

<!-- 本頁由 scripts/gen_docs.py 從 API 契約產生，請勿手改。 -->

這些 API 共 {len(REGISTRY)} 個操作，供網頁介面自己使用，不是對外承諾不變的介面，版本更新時可能會改。以下列出操作、方法、路徑與模型名稱。每個模型的欄位（JSON Schema）在原始碼的 `web/src/api/contracts.json`。

## 共通規則

- 路徑都在 `/api/` 底下，走與網頁介面相同的 HTTPS port。
- 登入：`POST /api/auth/login` 成功後以 session cookie 識別。未登入時回 401 `auth_required`。不需登入的操作：{ids(PUBLIC_OPS)}。
- 寫入（GET 以外）要帶 CSRF 權杖：先 `GET /api/auth/csrf` 取得，放在 `X-CSRFToken` 標頭。登入不需要。
- 距離上次輸入密碼超過 10 分鐘時，部分操作會要求先以 `auth.confirm` 重新輸入密碼。
- 設定檔標記為必須改密碼時，除了 {ids(PASSWORD_CHANGE_OPS)} 之外的操作都回 423 `password_change_required`。
- 回應一律是同一種外層格式：

```
成功  {{"ok": true, "data": <回應模型>, "error": null,
       "meta": {{"partial": false, "truncated": false, "notes": []}}}}
失敗  {{"ok": false, "data": null,
       "error": {{"code": "...", "message_key": "...", "params": {{}}, "field": null}}, "meta": {{...}}}}
```

- `error.message_key` 是介面字典的鍵，文字由 `GET /api/i18n/<語系>` 取得。
- 請求欄位不符合模型時回 400；`error.field` 指出是哪一欄。
"""]
    groups: dict[str, list[str]] = {}
    for op_id in sorted(REGISTRY):
        groups.setdefault(op_id.split(".", 1)[0], []).append(op_id)
    for group, op_ids in groups.items():
        out.append(f"\n## {group}\n\n")
        if group == "reports":
            merged = "、".join(f"`{a.value}` 併入 `{b.value}`" for a, b in MERGED_INTO.items())
            out.append(f"報表種類：{'、'.join(f'`{k.value}`' for k in specs())}。只為舊報表保留、不再產生的種類："
                       f"{'、'.join(f'`{k.value}`' for k in RETIRED)}（{merged}）。\n\n")
        out.append(table(("操作", "方法", "路徑", "請求模型", "回應模型"), (
            (f"`{o}`", REGISTRY[o].method, f"`{REGISTRY[o].path}`", f"`{REGISTRY[o].request.__name__}`" if REGISTRY[o].request else "—",
             f"`{REGISTRY[o].response.__name__}`") for o in op_ids)) + "\n")
    return "".join(out)


BLOCKS: Mapping[str, Callable[[], str]] = {
    "event-rules": event_rules, "traffic-rule": high_blocked, "detectors": detectors, "system-rules": system_rules,
    "thresholds": thresholds, "reports": reports, "retention": retention, "jobs": jobs, "ask-again": ask_again}
_BLOCK = re.compile(r"(<!-- gen:([a-z-]+) -->\n).*?(<!-- /gen:\2 -->)", re.DOTALL)


def fill(text: str) -> str:
    return _BLOCK.sub(lambda m: f"{m[1]}\n{BLOCKS[m[2]]()}\n\n{m[3]}", text)


def pages() -> dict[Path, str]:
    """Every page this writes to, as it should be."""
    out = {p: fill(p.read_text(encoding="utf-8")) for p in sorted(DOCS.glob("*.md")) if p != API}
    return out | {API: api_reference()}


if __name__ == "__main__":
    for path, text in pages().items():
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(REPO)}")
