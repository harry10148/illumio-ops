-- 6.19.8: why the PCE did not allow a record, when the reason is a rule rather than no rule allowing it: the
-- PCE's boundary_decision as it came (domain/flows.py: normalize_flow). '' — the PCE gave none (no allow rule);
-- 'blocked' — a Deny Rule; 'override_deny_rule' — an Override Deny. NULL: not recorded, as for every record stored
-- before this — it is not "no Deny Rule". Lab 2026-12-10: a Visibility Only host's inbound records under a Deny Rule
-- came as potentially_blocked with boundary_decision 'blocked'; the PCE's own GUI shows them as Potentially Blocked
-- only.
ALTER TABLE flows ADD COLUMN boundary_decision TEXT;
