"""Operations that ask for the password again when it was typed more than ten minutes ago (6.29.0): a console left
signed in must not be enough to change what the PCE enforces, who gets in, or where the evidence goes.

Every state-changing operation is in one of the two lists (tests/web/test_sessions.py): a new one has to be weighed."""
from __future__ import annotations

ASK_AGAIN = frozenset({
    # what the PCE enforces
    "quarantine.apply", "quarantine.remove", "rule_schedules.create", "rule_schedules.delete", "rule_schedules.pause",
    "rule_schedules.resume", "rule_schedules.update",
    # keys, certificates and who gets in
    "system.pce.update", "system.security.update", "system.security.session", "system.tls.import", "system.tls.update",
    # where alerts, reports and records go, and records that would be gone (how long they are kept too)
    "alert_pauses.create", "alert_pauses.update", "report_schedules.create", "report_schedules.update", "reports.bulk_delete", "reports.delete", "siem.dlq.purge",
    "siem.settings.update", "system.channels.update", "system.collection.clear", "system.collection.retention_run",
    "system.collection.update", "system.reports.update"})

NOT_ASKED = frozenset({
    # signing in and out; the password and the user name take the current password themselves
    "auth.confirm", "auth.login", "auth.logout", "auth.password", "auth.username",
    # what this product watches and reports: recorded in the operator log, and put back in the same place
    "alert_pauses.end", "alert_rules.create", "alert_rules.delete", "alert_rules.evaluate_now", "alert_rules.pack", "alert_rules.reset_state",
    "alert_rules.update", "alerts.mark_known", "alerts.note_add", "custom_reports.add_section", "custom_reports.delete",
    "custom_reports.remove_section", "custom_reports.rename", "hosts.tamper_note_add", "hosts.tamper_note_remove",
    "report_schedules.delete", "report_schedules.run_now", "system.collection.backfill", "system.display.update",
    "system.lateral.known_delete", "system.lateral.update",
    # one report, once: whoever is signed in can read it on the page anyway
    "reports.generate",
    # sent to what is already set up; a saved secret does not follow a changed address (settings.secrets)
    "siem.destination.test", "siem.dlq.resend", "system.channels.test", "system.channels.test_all",
    # the PCE counts or reports more often: no traffic is allowed or blocked by it
    "fleet.rate_apply", "rhc.enable",
    # used only once the certificate is imported, or the service restarted
    "system.tls.csr", "system.tls.renew"})
