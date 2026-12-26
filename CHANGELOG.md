# Changelog

All notable changes to illumio-ops are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/) —
a plain `<major>.<minor>.<patch>` scheme. (Tags through v4.0.0 carried a
`-topic-slug` codename suffix; the codename was retired in 4.1.0.)

## [6.33.0] - 2026-12-26

The documents were written again, for the people who install, use and maintain the product, and go out with it.

### Added

- The installation bundle has the documents as PDF files in `docs/`: quick start, installation and operations, user's guide,
  SIEM integration, architecture and development, and the API reference. They are in Traditional Chinese.
- The user's guide goes by what somebody wants to do (deal with an alert, look into a connection, isolate a host, get fewer
  notifications), and lists what every built-in alert and detection means and what to do about it. Those tables, the
  defaults and the API reference are taken from the program; a test stops a release whose documents name a page, a report
  or a number the program does not have.
- `scripts/demo_pce.py`: a made-up company's PCE, for development without one and for the guide's pictures.

### Fixed

- Investigate and the host page said that a part of the period had not been collected nearly every time they were opened:
  the few minutes since the last collection counted as a gap. They do so when the collection is more than half an hour late.
- Opening a group on the alerts list pushed the notification column off the page.
- SIEM: a destination that has personal data masked still got the account somebody typed at a PCE sign-in that failed, in CEF
  (`cs4`). It is masked now.
- SIEM: a relayed audit event whose changes were left out for their length says so in `flexString1`. The formats that are the
  PCE's own stay as the PCE writes them.

### Removed

- The 5.x documents and design files, the English README and the document index. They are in the history up to `v6.32.0`.

## [6.32.0] - 2026-12-26

Fewer notifications, without losing an alert: most of what one installation sent in four days came while its owner was
moving and upgrading the hosts.

### Added

- Maintenance windows (Alert rules and notifications › Notification channels): alerts are recorded and not sent, from now or
  from a set time, for 7 days at most. Critical alerts still go out unless that is turned off. When a window ends, each
  channel gets one message about what was held, and a system problem still going on is sent as usual. The console says on
  every page that a window is running.
- Each notification channel has its own lowest severity: LINE for high and above, mail for everything. An upgrade leaves
  every channel taking all alerts, as before.
- The rule test, the alert's page, the weekly report and the diagnostics say when an alert was held in a window or was too
  minor for a channel.

### Changed

- The webhook can receive an entry about a maintenance window: `status` is `held`, `id` and `subject` are null, and `facts`
  has the numbers.
- "Not notified" in the detection report counts alerts that no channel had.
- Setting or changing a maintenance window asks for the password again when it was typed more than ten minutes ago.

### Fixed

- Answering "Cancel" to removing a SIEM destination left a keyboard at the top of the page instead of on the button.

## [6.31.0] - 2026-12-25

What two days in service showed, and what people ran into while operating the pages: a review of every page's code, and
walks on a phone, with a keyboard and a screen reader, and as a busy administrator who is interrupted and presses twice.

### Added

- Alerts about events say where the change came from: the address and the account or API key, in the message, on the alert's
  page, on the Investigate page and in the SIEM record (`src`). A destination that has personal data masked does not get it.
- When a state an alert reported is over (the PCE, a collection, a job, the disk, a SIEM destination, a channel), whoever was
  told of it is told so once: from when to when, and whether the data of that time is all there. The alert's page says
  "still going on" until then.
- System › Diagnostics, and `diagnostics.sh` when the service is down: one ZIP to send to support, without passwords and with
  host names, addresses, accounts and mail addresses replaced by codes.
- Opening the TLS port with `http://` leads to the same address with `https://`.
- Alerts can be filtered by several severities at once, and the filter is in the address.

### Changed

- A PCE that does not answer is one alert. Its collections' failures are said separately only when they go on after it is back.
- The settings pages keep what is typed while a save is under way, and somebody else's save of something else no longer refuses
  yours. Only a value both changed is asked about. Saving the channels in one tab used to refuse the SIEM page in another.
- When the session ends, a page with something unsaved waits behind the sign-in and is still there after it.
- On a phone: fields do not zoom the page, buttons are as tall as a finger, tables are cards, and an alert opens as a page.
- Rule schedules are in the display's time zone and say so; one made in another zone keeps it. A time the clocks skip is
  refused. A schedule somebody else changed since it was opened is not overwritten.
- Backfill reads the days of the display's time zone, not UTC days.
- Investigate: choosing another period stops the reading from the PCE for the one before.
- Opening the console takes 354 KB instead of 1.3 MB, and opening it again 10 KB instead of 573.
- Alert details, settings and other answers are no longer kept in the browser's cache on disk.

### Fixed

- With a PCE that accepted connections and said nothing, twelve queries kept everybody out of the console for minutes. At
  most twelve requests wait for the PCE or another system at a time now, and the pages always answer.
- One client that connected to the port and sent nothing held up everybody's requests for ten seconds.
- `database is locked` after a restart on a slow disk: a small write takes two disk syncs instead of five, and waits longer.
- Mail recipients separated by the full-width "；" or "，" were saved as one address, and nothing was delivered.
- Changing the PCE's organization ID cleared the collected data without asking.
- An arrow key in the alert rules' table changed the rule's state and saved it.
- Investigate showed the numbers of one metric under the heading of another while a query ran and after it failed, and
  went blank when changing from an event list to flows.
- Emptying the DLQ, removing a section of a custom report, turning on Rule Hit Count and quarantining act on what the
  confirmation showed, or are refused when that has changed.
- Pressing twice made two notes, two "known" marks or two report sections. A mark made twice kept notifications off after
  one was taken back.
- A second certificate request made the certificate signed for the first one unusable.
- What could not be read is said, with a way to try again. The pages used to show it as "none", 0 or loading for ever.
- A page whose program fails says so and leaves the menu usable; it took the whole console down.

## [6.30.0] - 2026-12-23

What a first-time user, someone on call and a report's reader ran into when they used the product.

### Added

- Alert messages open the alert in illumio-ops: a link per alert in email and webhook, one link in LINE, Telegram and
  Teams. It needs the web UI address in Reports › Settings; the Notification channels tab says when it is not set.
- The Alerts page has a search: host, address, account, program, port or rule name.
- A new install keeps the sign-in page's language: the first sign-in sets it for the pages, the alerts and the reports. It
  followed the browser on the sign-in page only, and was English from then on.
- System › Background jobs: when each job last failed and what it said.
- Operator log: why something was refused or failed.

### Changed

- In lightweight mode, a report reads its own period from the PCE before the days it is compared with. A new install's
  first weekly overview used up the row limit in the month before the period and had no traffic at all. When the limit is
  reached now, what is missing is the comparison, and the report says from which day on.
- Weekly overview: alerts are counted as alerts, with how many sent a notification beside them ("58 alerts sent" were 5
  notifications and 53 records). It prints on two pages again.
- New connections: a management connection from a workload without a VEN, or between two managed hosts, is a finding. The first
  page said nothing needed action above a list of them. Without a finding, it points to the list.
- Lateral movement: a detection first seen after the period ended gives way to the period's own and says so.
- Printed reports keep a chapter's title and introduction with the table or chart it opens with.
- An alert's timeline says from when to when the traffic behind it was, instead of "Detection" at its first connection.

### Fixed

- The frame said collection was fine, in green, before a PCE was set, and with collection turned off.
- A report whose reading stopped inside its period, at the row limit, is not compared with the numbers kept of the previous one.
- A new install's report said that no VEN was out of contact before the inventory had been read.
- A wrong value in a channel or SIEM test says which field and what it must be.
- A SIEM source with records waiting for the next run says "Sending", not "Sent up to the latest".
- The operator log called a test the destination refused "Done", and a report that was only queued "made".
- Security risk: the card counting 4 severe findings above a list of 5 says where the fifth is from.

## [6.29.0] - 2026-12-23

### Added

- `backup.sh` in the installation directory makes one file of the settings, the web certificate, the application database
  and the reports (`--with-flows` adds the flow store and archive) while the service runs, checks a backup, and restores
  one. A damaged, incomplete or newer backup changes nothing; what a restore replaces is kept beside it.
- An alert when a certificate has 28 days left, again at 14, 7 and 3 days, on the last day and once expired: the web UI's own
  as it is served, the on-premises PCE's, and those of the SIEM destinations and the mail server.
- System › Security: how long a sign-in lasts when nobody uses it (30 minutes) and at the longest (8 hours).

### Changed

- A sign-in ends when nobody has used the page for 30 minutes, and after 8 hours in any case. The page says so shortly
  before, and the sign-in page says why. Until now a page left open stayed signed in for ever.
- Operations that change what the PCE enforces (quarantine, rule schedules), who gets in (keys, certificate, allowed
  addresses, sign-out times), where alerts, reports and records go (channels, SIEM, report schedules) or what is kept
  (collection and retention settings, clearing data, deleting reports, emptying the DLQ) ask for the password again when it
  was typed more than 10 minutes ago.
- The operator log also records automatic sign-outs, the password entered again, and backups made and restored.

## [6.28.0] - 2026-12-23

### Added

- Operator log (System › Operator log): who signed in and from where, failed sign-ins, every setting changed with what it
  was and is, writes to the PCE, deletions and files taken out. Kept 400 days; nothing in the product changes or deletes
  an entry. The rescue commands and the service's starts are in it. A SIEM destination can take it (`operation.*`).
- SIEM: a detection already sent that rises in severity is sent as a `detection_update` line.
- SIEM: detections and alerts carry the source and destination address, the account (`suser`), the program (`sproc`), the
  built-in rule's fixed name (`rule_key`) and a link to the product.
- `python -m illumio_ops.crosscheck siem` compares what was sent with what the SIEM received, from a file exported there.
- An alert when a background job does not end.

### Changed

- SIEM lines hold to one list of fields. Each is read back before it is sent, and one that does not hold goes to the DLQ
  with the reason. Control characters are replaced, every field has a limit, a JSON field stays whole, and what was
  shortened is named on the line.
- SIEM: `shost` is only ever a host. For alerts it held the rule, the event type or a detection's key, and for account
  detections the account.
- SIEM: new connections are sent 15 minutes after they are recorded. Until then a reply reported as a connection of its own
  could go out with its ends the wrong way round.
- Splunk HEC takes a batch in one request.

### Fixed

- A SIEM destination that did not answer kept the ones after it from getting anything, while they read as up to date.
- With the application database locked or its disk full no background job ran, the alerts among them.
- A damaged database made the service restart every ten seconds. It now stops and says what to do.
- After going back to a previous version, SIEM forwarding and event rules could skip what was collected next.
- SIEM destinations with an IPv6 address.
- A line break in a logged name could make up a log entry.
- Masked SIEM destinations got the user in a program's path and the names of directory principals; and had the event type and
  the rule taken out of alerts.
- Installing the same version again left no version to go back to; a failed one now puts the program files back.

## [6.27.0] - 2026-12-23

### Added

- A system check on the notification channels: one that fails three times in a row is reported through the others, and
  the alerts page says so. Upgraded installations get the rule.
- The investigation ranking opens with its first 20 rows and shows each row's share of the total.

### Changed

- An alert that could not be sent is retried for 24 hours, and goes as soon as the channel works again. It was given up
  after about seven minutes.
- A SIEM destination that takes nothing for 30 minutes is reported. Until now only a backlog above the set number was,
  which a quiet installation reaches after weeks.
- On a phone each alert, and each host in the by-host list, takes the full width; the lists no longer scroll sideways.
- A daily background job that fails is tried again every hour instead of the next day.

### Fixed

- Alert rules of the kind "N times within M minutes" missed matches that fell into two collections, or that were
  collected after the PCE had been unreachable.
- A policy change by a second person within the cooldown was not alerted: the cooldown now counts per person.
- When the mail server refused one recipient, the others got the same alert three times and it was recorded as failed.
  A recipient address with non-ASCII characters stopped the mail and every channel after it.
- Alert and report emails carry the Date and Message-ID headers.
- SIEM: with an expired HEC token every record went to the DLQ while the page said up to date. The records now wait, and
  the page says failing.
- SIEM over TCP or TLS: records sent just before the receiver restarted were counted as sent though it never read them.
  The batch is sent again.

## [6.26.0] - 2026-12-23

### Changed

- How long everything is kept is set in one place, Modes and data sources, and saved together: traffic, events, archives,
  alert records and reports. The alert rules and the reports pages say the number and link there. The API operation
  `alert_rules.retention` is gone; `system.collection.update` takes both numbers.
  "Run the clean-up now" cleans alert records and reports too.
- Reports: the address for links in emails and Rule Hit Count have a Settings tab; they were under the schedules.
- System: the pages that set something and those that only show how things are going are listed apart, and the PCE
  connection comes first. What collection has read, its gaps and its state are one card.

### Fixed

- The traffic report said its thresholds could be changed in the report settings; they cannot.

## [6.25.0] - 2026-12-23

### Added

- Settings pages say at the foot of the window that there are unsaved changes, with a Save button while the page's own
  is out of sight.

### Changed

- Notification channels: one that is turned off is folded, and says when it is filled in.
- PCE connection: the page is in three parts, connection, write key and advanced. The advanced part is folded unless
  something is set in it.
- Certificate: changing to a certificate signed by your CA is folded. Security: the account and the password are side by
  side. Fields are as wide as what goes in them, and cards have less empty space.

### Fixed

- Certificate settings said nothing after they were saved, renewed or imported, and some refused values were not said.
- Alerts page: a view or filter clicked at the moment the list arrived was lost.
- Event rule form: with every severity unticked the form asked for one, but Save still saved the rule with the last one
  that was ticked.

## [6.24.0] - 2026-12-22

### Added

- The alerts page says how many critical and high risks the detection page lists under "Needs attention". Those are
  standing risks that raise no alert, so the page read "critical 0" while they stood.
- Alerts by host: one row per host with its number of alerts, the highest severity and the rules that fired, the most
  severe first. A row opens that host's alerts.

### Changed

- Detection page: "Needs attention" comes right after what is happening, with a link at the top of the page; it was the
  last card. What is happening shows ten entries first, the rest on request.
- Alerts list: the hosts are under the alert's sentence instead of in a column that repeated them, and the Notification
  column names only what was sent, failed or waits. An empty cell means the rule only records, as the page says.

## [6.23.1] - 2026-12-22

### Changed

- Lateral movement settings: the page is much shorter. The labels only you can give come first, the management
  ports are listed by class, and the 27 thresholds are folded and grouped by what they tune. Thresholds that differ from
  the default are always listed, with the default. Detectors that run as they should are folded.

### Fixed

- The browser's Back and Forward ask before they leave a changed form, as links and tabs do.
- Lateral movement settings: a management port just added is shown before the settings are saved.
- Lateral movement settings: a built-in port removed and then added by hand can be saved; it was refused.

## [6.23.0] - 2026-12-22

### Added

- A new installation is told what to set up, in order, and every page says while the PCE connection is not set. It used
  to read "no alerts in the last 7 days".
- The alerts page says when no notification channel is turned on. An alert links to its rule, and says when the rule
  only recorded it.
- "Schedule it" on a report's card opens the form on that report.

### Changed

- Detection page: what is happening comes first, one entry for what one detector found about one host. Detectors that
  run as they should are folded; those that are off or see only part of the data stay listed.
- Host page: quarantine and the host's alerts come first, tampering is listed by change instead of by record, and the
  ransomware services nothing uses are folded. "Release" is offered only when there may be something to release.
- An alert's timeline says a repeated thing once, with how often, and what a PCE event means.
- A refused value says what is wrong with it, beside its field. A PCE that was not reached says why (refused, timed
  out, certificate) instead of an API path.
- Investigate: the program and user of a connection are under its hosts, and the table fits the page. Times that were
  not collected can be listed.
- VEN overview: two addresses of a host, the rest one click away. Modes and data sources: the settings come right after
  what the modes do.
- An address with no page says so instead of opening the alerts page.

### Fixed

- Detection page: "Who initiates management-port connections" took two minutes on 2.8 million flows; it takes two or
  three seconds. The upgrade adds an index for it (lab: 5 to 13 seconds).
- Leaving a changed form by a link or a tab of the page lost the changes without asking; only the side menu asked. The
  browser's own Back button still does not ask.
- Detection and system rules opened in the event and traffic form, where the severity they notify from was missing.
- A PCE connection could be saved with nothing filled in, and the display settings did not say they were saved.
- Data-loss alerts gave UTC times and codes; they use the display time zone.
- Leaving a page that waits on a slow PCE no longer keeps the next one from loading.

## [6.22.1] - 2026-12-22

### Changed

- Reports: after "Generate" the page goes to the produced reports. The templates page no longer lists them a second time.
- A report's card says it queries the PCE only in lightweight mode, where that is so. In the other modes the form says it
  for a period from before the traffic kept.

### Fixed

- The host page opens in a second instead of half a minute (lab: 34 → 0.5 seconds), and a detection alert's page in a
  fraction of one instead of three. Whether a host has a VEN was asked of the whole flow table, host by host. A host
  that was removed long ago still takes some seconds.
- An old alert's connections, and any old window in Investigate, are found at once: they were read up to now. The
  upgrade adds a small index for it (lab: 2 seconds).
- Host page: the ransomware note printed "{section}", and the policy sync state was the PCE's code.
- Jobs: a job that runs every 20 seconds said "every 0 minutes".
- Rule schedules: the page said "lightweight mode" in every mode, and that every schedule provisions by itself; by
  default a schedule changes the draft only.

## [6.22.0] - 2026-12-22

### Changed

- The weekly overview is two pages instead of nine: the key numbers, three things to do, the high detections that go
  on, the apps whose connections changed the most and four bars. The tables behind them are in the XLSX.
- A finding is explained in one report. The others give a critical or high one a line, count the rest and name the
  report that explains them. Terms are explained once, at the end; data notes past the first two fold, except those
  that say a number is incomplete.
- A thing to do is one sentence and where to start. The email subject is the report, its dates and two numbers; the
  "[illumio-ops]" prefix is gone — change a mail rule that filters on it.
- The other reports are about half as long (lab, zh_TW, pages before and after): security risk 17 → 8, traffic 16 → 6,
  lateral movement 12 → 7, new connections 11 → 4, app summary 8 → 3, rule usage 6 → 4, readiness 6 → 3, audit 4 → 3,
  VEN status 6 → 3. A list that repeated another, or a number a bar already shows, is in the XLSX only; the page names
  those tables at its end. What reads differently:
  - Security risk: one list of the ransomware services to act on, with what to do and on which hosts; one list of the
    connections that need a rule. The flows without a decision are in the traffic report.
  - Lateral movement: detections are one row per kind and host; pivots and the hosts that reach the most are one list.
  - New connections: the ones to look at first (into a critical asset, on a management port, from an address without a
    VEN) instead of the earliest 200.
  - App summary: each dependency says its environment and how many of its connections are not allowed. The form asks
    for the environment beside the app (only what carries both labels counts); adding up every environment is a choice,
    and the report says so. A schedule that names an app alone keeps adding them up.
  - Readiness: one list of the apps, the closest to Full first, with the connections that need a rule.
  - Rule usage: one row per rule, with the traffic that used it and the PCE's own hit count.
  - Audit: event types are named in words; sign-in sessions starting and ending are counted in one line.
  - VEN status: laptops and desktops are told apart from servers. Only a server out of contact for more than 48 hours
    makes "VENs out of contact" high.
- Potentially Blocked, Blocked and policy coverage are counted in connections in every report; security risk and the
  app summary counted flow records. Numbers of a report made before this version are not compared with.
- Firewall tampering and a cloned agent are "high" in the audit report, as in their alerts.

### Fixed

- A connection's decision is the stricter of the two its hosts reported. One the source let out and the destination
  would block was counted as allowed (lab: 3.4 of a week's 3.6 million "allowed" connections). The upgrade puts the
  traffic kept right (lab, 2.8 million
  records: three minutes, during which the console does not answer); the allowed share goes down and Potentially
  Blocked goes up.
- A live query for a decision together with a program or a user no longer misses the connections whose other end was the
  stricter one.
- The bytes of a connection still open are no longer added up: the PCE reports them as a running total every five
  minutes. Its volume counts once, when it closes. The hourly volumes the volume detector learned from before the
  upgrade stay as they were until they age out, so it is less sensitive for up to 15 days.
- Rule usage: replies, connections without a VEN at either end and what every VEN involved let through by itself are
  not counted as "no rule allows"; a disabled ruleset's rules are listed as disabled, not as unused.
- Readiness: an app without a host with a VEN is not scored, "ready" means grade A only, and the connections the
  draft would block count those blocked at the source.
- Pending policy changes: a draft that puts a Deny Rule into force is high risk.
- The opening sentences of VEN status and readiness add up to the total they give.

## [6.21.0] - 2026-12-22

### Added

- Five detectors get a built-in alert rule: account fan-out, unexpected initiating process, pivot chain, surge of
  blocked attempts and management protocol outside admin groups. No rule read them, so even a high detection stayed on
  the Detection page (lab: an account on management ports to ten hosts for three weeks). They send high and critical
  alerts and record the rest. An upgraded install gets them recording only; turn sending on per rule in "Alert rules".
- A detection rule can say from which severity it sends ("Send from severity"); below it an alert is recorded only.
- The Detection page says which detectors no alert rule reads.

### Changed

- A detection about one connection that only a network device reported (NetFlow through Flowlink) waits 15 minutes
  before it alerts, is listed or goes to the SIEM: until then its record may turn out to be the reply half of another
  connection. One a VEN reported does not wait. On the lab, 28 of a week's 62 medium alerts were such reply halves.
- An alert already raised for a reply half is withdrawn: kept and marked, out of the list, the counts, the reports and
  the SIEM ("N withdrawn" under the alert list shows them). The first runs after the upgrade go through the detections
  kept, so the alert counts of past days go down; the weekly overview says how many were withdrawn.
- A rule that never saw a high or critical detection alerts once when that detection is still going on (seen in the
  last 24 hours). It used to be taken as history and never alerted.

### Fixed

- An alert's evidence is found again. It was looked for in the second the alert was raised on, and was empty when a
  VEN's record replaced the network device's, or when the record was a reply half (31 of 68 alerts on the lab). It now
  shows the same hosts' connections within 30 minutes, or for a withdrawn alert the connections the other way at that time;
  when there is none it says whether the traffic is past its retention.

## [6.20.15] - 2026-12-21

### Changed

- APScheduler 3.11.4 (was 3.11.3). 6.20.14 has no bundle: its build refused a lock older than a fresh compile, as
  it should; 6.20.15 is 6.20.14 with the fresh lock.

## [6.20.14] - 2026-12-21

### Added

- Reports draw more of their numbers. A share bar shows what a whole is made of, every part in its legend with its
  number and share (the part with no answer — flows without a decision, apps without a score — is drawn, never left
  out of the whole); a ranking draws the first 15 rows of a table and says so when there are more. Weekly overview:
  alerts by severity, VEN states, modes, connections by decision. Readiness: apps by grade, the scores. VEN status:
  states, compatibility reports, modes. Security risk: connections by decision, modes. Rule hit counts: provisioned
  rules by what the PCE counted, the rules hit most. Severity is darker as it is more severe, in colour and in grey;
  the charts print without the browser's background option, and a ranking may continue on the next page.
- The report email draws the report's first four share bars after the things to do, and says how many more there
  are; the plain text says the same numbers. They are coloured table cells (mail clients drop SVG and background
  images), in the report's colours; HIGH, hatched red in the report, is dark orange in the email.

### Changed

- A Chinese report spaces no letters and titles its tables and charts in the text font: spaced monospace read as
  broken words.

## [6.20.13] - 2026-12-19

### Changed

- The offline bundle is half the size (59 MB to 29 MB). It carries python-build-standalone's stripped build of the
  same CPython 3.12.15 (the executable without symbol tables), and leaves out the libpython shared library, which
  the executable does not load (CPython is linked into it), Tcl/Tk 9.0, which the slimming had missed since it
  matched 8.x only, and ensurepip. The bundle is still whole: any earlier version upgrades with it, and
  `restore-previous.sh` works as before.
- The bundle carries no Python bytecode. What the build wrote named the build directory, so builds of one commit in
  different directories differed (and carried the builder's path); now they are identical. `install.sh` compiles
  the standard library in place instead (about half a second), and clears group and other write on what it and pip
  wrote, whatever the umask.

## [6.20.12] - 2026-12-18

### Changed

- The offline bundle is reproducible: building one commit again gives the same SHA256, so a bundle can be checked
  against a rebuild. Entries are sorted, carry the commit's time (`SOURCE_DATE_EPOCH` overrides it), and are
  root-owned with group and other write cleared (they followed the builder's umask, often 664/775); gzip stores no
  name or time. Two builds of 6.20.11 differed only in these.

### Fixed

- English counts agree with their nouns: "Purge all 1 lines?", "Delete 1 reports" and "1 hosts do not report" read
  "1 line", "1 report" and "1 host does not report"; the "(s)" endings are gone. A dictionary string names the
  noun's two forms as `{n|line|lines}` (zh_TW needs none), and a test flags a count put before a plural noun
  without it. Report text and alert titles change for a count of 1.
- Two of the 16 built-in event rule names 6.20.11 put in sentence case still had Title Case in English:
  "Ruleset Changed" → "Ruleset changed" (as the 6.20.11 note already said) and "API Key Created / Deleted" →
  "API key created / deleted". Update a SIEM search or mail filter that matches either old title; the SIEM
  signature and `rule_id` do not change. A test now checks all 16 names.
- A failed PCE events read was logged as "traffic query failed failed (HTTP 401)". It now reads "events query
  failed (HTTP 401)"; traffic queries still say which stage failed ("traffic query poll failed").

## [6.20.11] - 2026-12-16

### Changed

- Accessibility (WCAG 2.1 AA), from an audit of every page:
  - The tabs on Reports, Alert rules and Workbench are real tabs: the arrow keys, Home and End move between them, and
    a screen reader hears "tab 2 of 3, selected" and reaches the panel they control. They used to say "pressed".
  - The keyboard focus ring uses the darker accent (`--focus-ring`). The bright accent measured 2.8:1 on the warm
    surfaces, below the 3:1 a focus ring needs; the darker one is above 4.4:1 on all of them. `<summary>` and other
    focusable elements now show the ring too.
  - The browser tab names the page ("Alerts · illumio-ops"), not just the product, so tabs and history can be told
    apart.
  - A form field that failed to save is marked invalid (`aria-invalid`) and gets a red border, on PCE connection,
    Security, TLS, report schedules and alert rules. A screen reader used to hear the error but not which field.
  - Every checkbox, radio, chip remove × and the Fleet row checkboxes have a target of at least 24×24px (WCAG 2.5.8).
    The boxes keep their 16px look; their label rows grow by 2px.
- Wording, from a UX-copy review:
  - A confirmation names its action. "Delete rule", "Delete schedule", "Turn on and Provision", "Purge all" and so on
    replace "Confirm" and the DLQ's "Yes". Delete schedule, delete custom report, remove known cause and stop known
    detection now ask a question first; before, they showed only two buttons.
  - System › Lateral movement settings: the button that stops treating a detection as known reads "Notify again"
    (恢復通知). It used to read 取消 in Chinese, next to a 取消 that meant the opposite.
  - The Lost Agent rule reads 發現 Lost Agent. 已找回 sounded like the problem was solved; it means the PCE deleted
    the host while its VEN still runs. The alert's explain button reads "Show the rules that apply" (查看適用的規則).
  - Errors say what to do next: the PCE cannot be reached (now with the reason, such as timeout or dns), the PCE is
    not set up, HTTP 403, a server error (look up the reference in the log), the Rule Hit Count report could not be
    pulled, and more. Every missing-write-key message points to System › PCE connection.
  - Empty lists say how to start: report schedules, SIEM destinations, rule schedules, notification channels, known
    detections and critical assets.
  - English: one name per thing. These are "ruleset" (it had ten spellings), "VEN" (not agent) and "sign-in" (not
    login). The product's address is the "web UI" (not GUI), and the label is the "Quarantine Label". US spelling
    throughout. `tests/i18n` checks this now.
  - Traditional Chinese: a host is 主機 (some pages said 設備; 設備 now means only a network device). The reader is
    always 你. The product calls itself illumio-ops, not 本工具, 本產品 or 這套工具.
- Layout, from a design review:
  - A card's section name ("Known causes", "Footholds", "Where each destination stands") is a 14px heading in the body
    color. It was an 11px grey label, smaller than the text under it, so long pages (Detection, a host) were hard to
    scan. What it names now starts 8px under it; the gap was up to 48px.
  - System shows its section name, then its pages as pills with the current one filled, then the page's own title.
    The underlined tabs above the title looked unlike the tabs on Reports and Alert rules.
  - The new-rule event picker shows its category counts in the body color. Orange stays for actions and the current
    place.

- Design system, from a design-system review:
  - The radio is drawn like the checkbox (a 16px ring, a filled dot when chosen), not in the browser's own look.
  - Fields darken their border under the pointer and look disabled when they are. Buttons and fields share one
    disabled look (it was .7 for buttons and .45 for checkboxes). Buttons show a pressed state.
  - A button drawn as words is ink with an underline, never the accent. The rule picker's "already in" link was
    orange. Built-in and changed rules are marked with the standard tags.
  - Under the hood: the tabs, Segmented and filter rows share one set of styles. The quarantine and VEN rate
    dialogs share one `InlineDialog` (focus, Escape, close). The unused `Button`/`LinkButton`, 12 unused tokens and
    dead CSS are gone. Weights, letter spacing, durations, rails, rings and small control heights are tokens, and
    `tests/gates/test_css_tokens.py` fails on a hard-coded value. The current place is marked by `aria-current`.
    `ui_rules` now also catches a button drawn in the accent and a framed `*-tag`.

### Notes

- The English names of 16 built-in alert rules change to sentence case, with VEN and sign-in. Examples: "Agent
  Tampering Detected" → "VEN tampering detected", "Login Failures" → "Sign-in failures", "Rule Set Changed" →
  "Ruleset changed". The name is the alert's title in email, chat and SIEM lines, so update any SIEM search or
  mail filter that matches the old title. The SIEM signature (`alert.<type>`) and `rule_id` do not change.

## [6.20.10] - 2026-12-16

### Added

- Audit events in the `cef` and `syslog_cef` formats end with `act`, the action: the part of event_type after the
  resource, for example `act=inactive_ven_cleanup`. A SIEM had to cut the action out of the Signature ID, which loses
  its last part when the PCE leaves the status empty. It is the last key, so every key the line had before stays in
  its place. `cef_pce` still mirrors the PCE's own line and does not add it.

### Notes

- This product's own events (detections, alerts, new connections) already use `act` for the traffic decision
  (allowed, blocked, …). A SIEM chart grouped by `act` now also shows audit actions unless it filters on `cat`
  (`audit_events` for audit events).

## [6.20.9] - 2026-12-12

### Fixed

- Three Traditional Chinese strings ran an English word into the Chinese next to it: API key新增 (the alert rule on
  API key changes), API key錯誤 (its explanation, both from the 6.20.7 rename of API 金鑰) and Provision其他 (the
  error when a Ruleset has Draft changes). They now have the space every other string has, and a gate checks every
  zh_TW string and Chinese doc for it.

### Notes

- Reports generated before 6.20.7, and the conclusions the Reports page stored for them, keep the wording and the
  capitals they were generated with (for example 跨環境管理連線). The page shows what was saved at the time;
  generating the report again gives the current wording.

## [6.20.8] - 2026-12-12

### Fixed

- On a lightweight install, System › Lateral movement settings said under each of its 21 detectors that no traffic
  is kept and how to change the mode. The page now says it once at the top, and each detector shows only its state.
  That line also said 完整或告警收集模式; it now says 告警或完整模式, as everywhere else.
- The reports list called its email column 寄信, and the SMTP hint said each recipient gets one 信; they now say 寄送
  and 郵件, as the rest of the report and channel pages do. A gate keeps these forms out.

## [6.20.7] - 2026-12-12

### Changed

- One name per thing across the Traditional Chinese text, after a full read for "same thing, two names":
  - The collection modes go by the names the setting shows: 輕量模式, 告警模式, 完整模式. 基本模式 was 輕量模式 under
    another name, and 進階模式 meant "alert or full", so features that need kept traffic now say 需要告警或完整模式
    (some said 告警模式 alone, though full mode does it too), and the switch is always 改為. The status line under
    the product name shows the mode in use (輕量／告警／完整模式). English follows: lightweight mode, alert or full
    mode, and English sentences now name System › Modes and data sources, not a "Data collection page".
  - 設備 is the one word for a device: the hints that said a multicast address goes to 一群裝置 now say 一群設備,
    as the alerts page and the menu do.
  - 程式 for a process (labels and sentences mixed 發起端 process and 發起端程式), API key and 寫入用 key (not
    API 金鑰), 事件告警／流量告警, 排名, 首次出現／最後出現, 連線次數, 回報判定, 傳輸方式, 稽核事件, 郵件, 網頁介面,
    IP List, 沒有資料, 已送出, 未防護的服務, 目前模式, 拒絕執行, 操作者, 另有 {n} 台, and a menu page is named in
    「」 (「調查」頁).
  - Each detector and the alert rule on it share one name, in both languages: 管理 port 扇出 (Fan-out on
    management ports), 跨環境管理 port 連線, 帳號從新的來源主機連線, 可疑工具連線內部主機, 連線方向反轉, 既有主機對
    出現新的服務 port. The SIEM detection title and alert email use the new name; detections and rules are keyed by
    id, so nothing fires again, but a SIEM search on an old title needs the new one.
  - A report, section or table named in a sentence is written in 〈〉, as most already were; 「」 is for buttons,
    options, columns, numbers and pages.
- Report headings keep the case they were written in: the table headers, table labels, cover line and appendix were
  shown in capitals, which made Full and Provision read FULL and PROVISION. The GUI already did this.

### Fixed

- 6.20.6 sent readers to 系統 › 報表設定 and 系統 › 通知通道, which are no longer in the menu: report settings are
  under 報表 › 排程 and notification channels under 告警規則與通知 › 通知通道. The page gate read the translation
  keys, not the menu, so it let them through; it now reads the menu the pages register (hidden items left out) and
  their tabs, for English too. A gate keeps the names that lost out of zh_TW and the Chinese docs.

## [6.20.6] - 2026-12-12

### Changed

- Traditional Chinese uses Taiwan's words, not the mainland's: 線上 (online, the VEN status report and VEN overview),
  用戶端, 目的端 (the serving side in the workbench and rule summaries, as the alert conditions already said),
  時間戳記, 批次, 安全政策, 本機, 非受管, 非作用中, 送到 (policy sent to VENs), 限縮 (rules), 儲存 (flows kept locally);
  the guides and README say 安裝套件, 退回 5.x, 安裝目錄, 排除重複, 彙總, 連入. The migration report's sections read
  原樣遷移／轉換後遷移／未遷移 (「帶過」 reads as "skipped over" in Taiwan). A gate keeps the mainland words out of
  zh_TW and the Chinese docs.
- One name per thing: 連線量暴增, 目錄查詢暴增, 非管理群組使用管理 port, 資料匯集, 解除配對, 事件嚴重度, 收件者, Ruleset,
  Deny Rule, Override Deny, 發起端程式, 勒索評等, Provision 說明 (the audit report's provision column).
- On an install shown in Traditional Chinese, the SIEM detection titles and alert emails use the new names (for
  example 量暴增 is now 連線量暴增). Detections, alerts and rules are keyed by id, not by these names, so nothing
  fires again; a SIEM search on the old Chinese title needs the new one.

### Fixed

- Sentences that sent the reader to the 「資料收集」 page, 「橫向移動」 settings or 設定 → 報表 named pages the menu
  does not have; they now name 系統 › 模式與資料來源, 系統 › 橫向移動設定 and 系統 › 報表設定, and a gate checks that
  every page a sentence names is in the menu. The schedule hints said 恢復 for the button labelled 繼續.

## [6.20.5] - 2026-12-12

### Fixed

- 6.20.4's hints said a connection with a multicast end is always left out. As with a public address, an end the
  PCE records as a Workload stays inside: on the .106 lab, three IGMP packets to 224.0.0.1 were recorded at the k8s
  node that got them, and went to the SIEM as east-west. The rule condition hint, the SIEM setting hint and the SIEM
  guide now say "not a Workload" for multicast addresses too.

## [6.20.4] - 2026-12-12

### Fixed

- Opening an old alert rule address (/alerts/rules/<id>) of an event or traffic rule moves to the rule's new form once
  the rule list answers. If the user had already clicked elsewhere, that move took them back to the rule. It now
  happens only while the user is still there, as 6.20.2 did for the other pages.

### Changed

- Multicast addresses stay left out wherever public addresses are, and the texts now say so. A multicast group is a
  group of devices, not a host of the estate. The detectors, the lateral movement graph, the alert rules' "Public
  addresses" exclusion and the SIEM's east-west only setting leave it out with the internet. Judged as a host, many
  hosts sending to one group would read as new pairs or data staging, and the .106 lab's 550 such new connections
  would go to the SIEM. The hints for the rule condition and the SIEM setting now name multicast addresses. Reports
  still count them on their own, not as public (6.20.2).

## [6.20.3] - 2026-12-11

### Fixed

- When a report's previous period is no longer kept, the report compares with the key numbers recorded for that
  period. Before 6.20.2, the new connections report recorded its public and non-public address counts with multicast
  addresses counted as public. Comparing those with today's counts would show a change that did not happen. These
  two numbers now compare only with values recorded from 6.20.3 on. Before that, the report shows no previous value
  for them. The same rule covers the retired unmanaged endpoints report's values.

## [6.20.2] - 2026-12-11

### Fixed

- A click in the navigation could be undone by an answer still on its way to the page being left. The browser moves to
  the new page's address first and draws it a moment later. If the alerts list came back in between, the alerts home
  wrote its own address again, and the user was back on it with the click lost. Run now, saving or deleting an alert
  rule, and the investigate page did the same after their answers. Each now leaves the address alone once the user
  has moved on. Local full test runs caught it, as an e2e test that failed now and then.
- The new connections report counted a multicast address as public: 239.255.255.250 (SSDP, devices finding each
  other on the local network) headed the public addresses of the .135 lab. A multicast address is now its own kind,
  "Multicast (to a group of devices, not one host)", counted with the non-public addresses. The cross-check tool counts
  the same way.

## [6.20.1] - 2026-12-11

### Fixed

- A security risk report made without an XLSX listed every ransomware service of every host in "Each host's score
  taken apart", up to 200 rows, all with contribution 0.0 on the lab installs. As with an XLSX, the HTML now lists the
  services that lower a score and counts the rest in one sentence.
- At 760 px the produced reports list was wider than its frame (780 px in 736 px), and each row's delete button was
  cut at the edge. A report's period now breaks between its two dates when the row has no room, and below 900 px the
  list's cells keep 8 px on each side instead of 16, so it also fits with wider fonts.
- A report's notes on a long table wrote its row count without thousands separators beside a count with them
  ("1,122 services ... 1122 rows, in the XLSX"); the counts of rows shown, printed and in the sheet now have them.

## [6.20.0] - 2026-12-11

The 17 report types generated before this release are now 12. `ReportType` still has 18 names because Rule Hit Count
was retired earlier. Four reports join matching reports, and effective policy expanded to IP addresses stops with no
replacement. Old reports and files remain readable and downloadable.

### Changed

- Network inventory joins Traffic; unmanaged endpoints joins New connections; Detections and alerts joins Lateral
  movement and detections; ransomware protection joins Security risk. Old reports remain listed with “Now part of”
  labels (「已併入」); the effective-policy report is labelled “No longer produced” (「已停止提供」).
- Schedules for the four merged report types are rewritten to their replacement on upgrade. Policy-resolver schedules are removed, with each schedule's name, frequency and format written to the upgrade log. The upgrade plan (`install.sh --report-only`, and the prompt before an upgrade) lists these schedule changes first; it no longer says the settings are kept as they are when they are not. `report_failing` alerts from rewritten schedules carry the replacement report type.
- New report files use the surviving report type's filename prefix. Existing files keep their names and remain downloadable. New `/api/reports` rows use the surviving type in `report_type`; stored rows are unchanged.
- Previous-period numbers for moved KPIs continue from the retired type's last report when that report is the
  previous period (the same length, ending where the new one starts, the same filter) and counted traffic the same
  way; otherwise those numbers have no previous value and the report says so, as for any other.
- JSON and CSV generation is removed because no current report type offers those formats. Existing stored JSON and CSV files remain downloadable.
- Detections and alerts are now part of the lateral movement report. The merged report reads detections from the install and pulls traffic from the PCE only for its exposure chapters when the install no longer keeps the period; a failed or incomplete pull leaves those chapters with a reason and does not fail the report. It no longer reads archived traffic for those periods, and failure alerts for migrated schedules name `lateral_posture`.

### Fixed

- A lateral movement report for a period the install no longer keeps computed its exposure from the last 30 days
  rather than from the period, so an older period showed no hosts beside its own management traffic (lab: 0 pivots
  beside 118 admin flows). It is now computed up to the period's end, and the focus list (today's state) no longer
  makes findings for a period that ended more than a period before it was made; one data note says so.
- Ransomware chapters said "No service on the fix-first list" beside that list when no service had an allowing
  decision, and "No daily snapshot" when every day's snapshot showed 0% protected. They now say what the data shows;
  in lightweight mode the allow-rule chapter, which has no list to read, is left out.
- A lightweight lateral movement report no longer lists the two detection numbers it never measures as "no data".
- The readiness report's note on reading predicted blocks a day at a time said the period's traffic passed the PCE's
  limit. Since 6.19.9 a period is also split when the store holds more than 90% of the limit, which the PCE might not
  have reached: the note now says "near or past".

## [6.19.9] - 2026-12-10

The readiness report no longer takes hours. Its predicted blocks ask the PCE to recompute the period with the draft
policy, a piece at a time once the period passes 50,000 records. On lab .106 every query took about 90 seconds, the
afternoons came back at the limit even three hours at a time; at the first day's pace a week would have taken
about an hour and a half (the run was stopped after its first day), the PCE reports behind it waiting, and the
number was still a floor. With 6.19.9 the same week (a copy of .106's data) took 13.8 minutes in 13 queries,
none at the limit and none left unread.

### Changed

- Only the flows into a workload are asked for: the predicted blocks count only those into managed hosts. Lab
  2026-12-03, 12 hours: 7,860 records instead of 20,409, the 4,132 into managed hosts all among them, and the
  same predicted blocks asked both ways (17 flows, 659 connections, the same six groups).
- A window the store already holds more of than the PCE would give back is split without asking (a report with no
  filter of its own): a query the PCE stops at the limit takes the longest. The store's count is within 1% of the
  PCE's (lab: 7,845 against 7,860).
- No query of the predicted blocks starts after 30 minutes. The hours not asked are said beside the number and
  under its table, and the number is then a floor, as for a capped answer. With nothing found in a period not read
  whole, the table no longer says the draft blocks nothing.

## [6.19.8] - 2026-12-10

A Potentially Blocked connection is not always one no rule allows. On a host in Visibility Only a Deny Rule only
records what it would block, so the PCE reports such a connection as Potentially Blocked too; its GUI shows nothing
more. The PCE's API marks it (`boundary_decision`). Lab, 2026-12-10: a Deny Rule on podman's tcp/3000 made dev's
connections to it Potentially Blocked, marked "blocked". The reports said "no rule allows it, write the rule".

### Added

- Each flow record keeps the PCE's reason (migration 0023). Records stored before are not recorded, which is not
  "no Deny Rule"; a record pulled again after the upgrade gets it.
- Beside the Potentially Blocked number of the traffic, weekly overview and security risk reports, in the security
  risk report's Potentially Blocked chapter, and in the findings that count Potentially Blocked flows (B001, B003,
  L008): how many of them the PCE marked as ones a Deny Rule or an Override Deny is set to block. A rule already
  says to block them: they are not rules still to be written, and Selective blocks them as Full does. With records
  stored before the upgrade in the same count, the sentence says "at least"; a reason other than these two is
  not said as a Deny Rule. Nothing is added where the PCE marked none:
  NFR's 3,433 Potentially Blocked records of 2026-12-09 carried no reason.

### Changed

- The words that said a Deny Rule cannot cover a Potentially Blocked flow: B003's name and description ("no rule
  allows", not "no rule covers"), the security risk chapter title ("Traffic not allowed"), its introduction (no
  longer "the traffic data cannot tell"), and the glossary entry for Potentially Blocked.

## [6.19.7] - 2026-12-10

### Fixed

- The note on the pivot chains left out no longer says they were all standing paths. Replaying lab .106, the new
  rule makes 6 chains on 2026-12-03, where the old one stored 9: the note says some of them would not be made
  now and which cannot be confirmed one by one, as the 6.18.0 note does.
- While the first backfill runs, the lateral and detections reports say the detectors that wait for the baseline
  start once it is done: the days may already reach the requirement then, and "30 of 30 days, not complete" read
  as a contradiction.

## [6.19.6] - 2026-12-10

The pivot chain no longer reports a standing path. Lab .106 listed ca → ftp → d-api as a high finding every day: two
jobs on their own schedules (a backup from ca to ftp every 10 minutes, an SSH session from ftp to d-api every 45),
that only meet in time.

### Fixed

- A pivot chain needs at least one new leg: one the baseline first saw no earlier than the chain window before the
  period, or one the baseline does not hold. Two legs that have both run for days are a standing path and not a
  detection. On .106, 68 of 101 stored chains were two standing legs. The detection run now reads the baseline for
  every management-port connection, the lookback included, so either leg can be judged.
- The pivot chain waits for the baseline to be full, as the other baseline detectors do: until then every leg looks
  new. A new install reports no chains before then. The lateral report said so for its detections; the detections
  report now says it too: until the baseline is full, the kinds it marks "judged only once the baseline period is
  full" have not judged, and their 0 does not mean nothing happened.
- A host that registers again with the PCE gets a new id, so its connections are new to the baseline: on the day it
  registers again, a chain through it is still reported once (.106: ca registered again on 2026-12-03).
- A run of 30 or more characters without a space (a generated process name, a hash, a long path) may break inside a
  report table: a 102-character process name held the detection list 111 px wider than an A4 page, cut off in
  print. The text read or copied is the same.

### Changed

- Pivot chains made by the old rule and not found again since are left out of the reports that rank, count or list
  detections, and those reports say how many, from when and why. They stay stored as made, as the detections set
  aside in 6.19.3 do. The flow store is at version 22 (detector_change); the upgrade marks the pivot chain changed
  only on a store that holds pivot chains.
- The focus list made before the detection rules last changed is not read: the home page and the lateral report say
  it is not made yet until the hourly analysis makes it again, 30 seconds after the upgraded service starts. In the
  preview the old list still led the lateral report with the ca → ftp → d-api chain while the report's own note said
  those chains are left out.
- The key numbers are counted as of 6.19.6: a report compares only with an earlier report counted alike.

## [6.19.5] - 2026-12-10

What a reader with no Illumio background still misread in the 6.19.4 zh_TW reports of the two lab installs (.106
19 items, .135 20), each checked against the data.

### Fixed

- The lateral report's key numbers are the latest analysis whenever there is one, as its sections and findings are;
  the stored snapshots give only the previous number, compared when counted alike, with the day it is of; the
  numbers say once, naming them, the analysis's time. 6.19.4 showed the period's last snapshot (12
  cross-environment pairs) above a table and a finding of 13, with a note between them that the reader read past.
  An analysis made more than a period after the period ended (an old period made again) is not compared with the
  period before it: it is the state now.
- The pivots section says how many of its hosts are earlier records, as the reach ranking does; L006 says "host
  records" when some are earlier records, not "hosts".
- L001 and L006 name the Deny Rule as the way to block in Selective: they said only "remove the rule" or "wait for
  Full", and removing an allow rule blocks nothing in Selective.
- The uncovered-traffic section no longer says Blocked means no rule allows it: a Deny Rule blocks too, and the
  stored traffic does not say which. Potentially Blocked is "usually" no rule: a Deny Rule on a host in Visibility
  Only reports Potentially Blocked too (Visualization guide). L001 and L006 say a Deny Rule is enforced only on hosts
  in Selective or Full.
- "Between two apps" is not said of a pair whose destination has no app Label; the advice is to label it first.
- Rankings with two hosts of the same name (container replicas) add the host's address or the end of its PCE id,
  and say so under the table, instead of showing one pair twice.
- The directory-port sources say their change in per cent below twice, and that only the top sources are listed:
  twenty rows of 0.88 to 0.91 all read "0.9 times". The NFR PCE shows a drop the same way (389/tcp, one day about
  7% below the previous week's daily average); the per-source size is not reconciled.

### Changed

- Wording that read as more than the data says: the share of allowed connections is called a share; "into managed
  hosts" is "destination is a managed host"; new connections and the Full estimate say against what; one record per connection says a record holds many connections; the
  highest rate is an estimate and a lower bound; new connections are new against the baseline; tampering is a
  firewall change the PCE recorded as tampering; L007 is "reaching", not "accessing"; L008 is a path, not an
  attack; a focus host is the one its finding's details show the most of, not "first in the ranking" (read as the
  most at risk); Potentially Blocked got through in the period, not "today"; policy provisions are draft changes
  made live; reach is over paths, not direct connections; Full estimates keep the rules unchanged; the
  cross-environment reason gives no direction; a VEN not reporting hides what that host reports, not what the
  other end records; the findings may be older than the period, so they can outnumber its new high detections.

## [6.19.4] - 2026-12-10

What the 6.19.3 acceptance found on the two lab installs: every high and critical finding and every first-page
sentence checked against the data, and a reader with no Illumio background reading the zh_TW reports.

### Fixed

- The lateral exposure graph (L006's blast radius, the pivots, the lateral page) and the management-port initiator
  rankings leave out destinations on the internet: on .106, 45 of the graph's 112 hosts were a BitTorrent client's
  peers, most of TP-PC's blast radius, and qbittorrent.exe led the "management port" initiators. 6.19.3 had taken
  the internet out of the findings only.
- The graph's numbers stored before 6.19.4 (pivots, critical assets reached), counted another way, are neither shown
  nor compared: the lateral report's first page said 8 pivots from a snapshot made before 6.19.3, its table 5.
- The lateral report's key numbers say so when the period's last day and the latest analysis, which its sections
  and findings show, differ (.106: 12 cross-environment pairs on the first page, 13 in the table and the finding,
  a pair first seen in the analysis two days after the period); its daily chart leaves out days counted another
  way.
- L006 and the reach ranking say how many of their hosts are earlier records of a host now known by another key
  (a Workload the PCE removed when the host was paired again, an address recorded before it was managed): on .106
  ca was in the graph under six Workload records and its address. They are counted, not merged: that they are one
  machine is not something the data says.
- L006 does not count an address on the internet as a host: one that connected in on a management port is an
  entry point, not a host of the estate to take over (.135: six reached 34 hosts each); the reach ranking says how
  many of its rows are such addresses.
- L006 says not blocked, not allowed: its reach counts Potentially Blocked and unknown connections too.
- An account is no longer listed among the hosts a finding involves.
- B005 does not say its two shares differ when both are the same; a share that is there prints as "less than
  0.1%", not 0.0%; the ranking note under a finding's hosts no longer says "by connections" over counts of records.
- The weekly overview says the alerts were about no single host, not that there was no alert; the first page says
  when no key number can be compared with the previous period.

### Changed

- Wording the reader test read as more than the data shows: cross-environment pairs are counted by direction and
  say so; a detection's last seen and times run to the report's making; B006 is named for what it counts, not
  "high lateral movement"; a finding's first in rank is where to start, not "the most"; the maturity is a score,
  not a percentage; the period's dates are local and the PCE's days UTC; "collected for the whole period" is of
  what the PCE received; Telnet/FTP's advice and the cross-environment risk no longer assume what the data did not
  show; app columns are Labels; the detections intro is not shown above "no detector ran".

## [6.19.3] - 2026-12-10

Findings, detections and key numbers that said more than the data shows: a check of every high and critical finding
on the two lab installs against their stored traffic.

### Fixed

- Detections the rules before 6.18.0 made, and that the current rules have not found again, are left out of the
  detection and lateral reports, the home page's focus list and the lateral page; the reports say how many were left
  out and why. On .106, 98% of the high and critical detections of 2026-12-02..12-08 were these. Nothing stored is
  changed or deleted.
- The findings that read ports or count reached hosts (B001–B003, B006, B007, L001–L003, L005, L007, L008) judge only
  destinations inside the estate: a public address no workload holds is the internet, not a host to move to Full or
  ringfence. On .106, B007 had read a BitTorrent client's 111,954 peers as hosts one account reached.
- B007 (one account reaching many hosts) counts management, database and identity ports, and a local account (root,
  SYSTEM, a macOS daemon's account) per host, named with its host: on every port it counted mDNS, AirPlay and SSDP as an
  account's, and root on different hosts as one account.
- A pivot host is one a path goes through: a host only connected to (a file server) or only connecting out is no
  longer listed, and the pivot texts no longer say many paths, or paths to critical assets, go through it. On .106 the
  "once all in Full" pivot was a server that reached no host.
- A port list cut at its top says how many ports and flows it left out ("305 flows" listed ports adding up to 304);
  the name-poisoning finding (L002) names only the protocols the period showed; L006 says its reach counts every
  connection that is not blocked, not only allowed ones.
- Key numbers counted before 6.19.3 are not compared with this period's; the weekly overview's alert counts have no
  better or worse (0 to 3 system alerts had read as riskier, 620 fewer as better).

### Changed

- The lateral report on a lightweight install says once that no detector ran; L008's lead names the destination app
  label ("the destination app infra"), not a bare value that read as a host; the maturity score's "with it at full
  marks" says the other parts stay as they are, and the enforcement part is named as the score it is.

## [6.19.2] - 2026-12-09

What reader tests of 6.19.1's four reports read wrong, a slowdown 6.19.1 brought, and hosts it named as removed that
were not.

### Changed

- The first page of the four reports opens with what got worse, better or stayed the same since the previous period,
  and with the most serious finding and where most of it is — the lead finding of the first thing to do, so the two
  name the same hosts; the email says both under its numbers. When nothing
  got better or worse and most numbers have no previous value, that is said first, so "unchanged" no longer reads as
  the week unchanged. The words explained come after the things to do.
- The first page names the rules that could not be evaluated (at most three) and says that is not "checked, found
  nothing"; on a lightweight install the lateral report says before its numbers that no detector ran.
- Potentially Blocked may include connections the business needs that no rule was written for yet: the reports say
  so, and that rules for them come before the switch to Full; the lateral "once all in Full" estimate says the same.
- The ransomware-port finding says it is a path ransomware could spread on, not an attack seen; the cross-environment
  advice names the cross-environment connections' ports and destinations; the switch-to-Full action starts from the
  most serious finding and has service owners confirm each batch; the Telnet and FTP advice says who finds the
  systems and who stops allowing the connections; the detection and directory-server texts say who checks and how.
- "Traffic that can only be watched" is "traffic with no decision reported". The security score says it is progress,
  not risk. New lateral detections say how many are high or critical and that each is a sign to check; pivot hosts
  are not to be taken out of service. The weekly count of new connections is change, not better or worse.

### Fixed

- 6.19.1 named unmanaged workloads (network devices and other hosts without a VEN that are still in the PCE) as
  removed hosts; they are named by their hostname again, as the detections report names them. A removed host whose
  name a managed host has now is said to be an earlier record. A host named only by the lateral analysis is looked up
  over the analysis's window, not only the report period.
- 6.19.1 doubled the lateral report's time on a large store (30 s to 62 s on .106) by looking up every host outside
  the inventory; the lookup is back to the hosts 6.19.0 looked up.
- The glossary said a Blocked connection is one whose destination enforces policy with no rule allowing it; it is
  also one a Deny Rule blocks (Selective enforces those) or a host in Full blocks going out (Illumio Visualization
  and Security Policy guides).
- B003 said a connection passes because its destination is not in Full; it is the end of the connection that has a
  VEN (the source, when the destination has none).
- The lateral directory section said it counted allowed and unknown connections only; it leaves out blocked ones
  only, so Potentially Blocked connections count too.
- The weekly VEN table opened with "no VEN went out of contact in this period" beside a first page counting one out
  of contact now; it now says first that those out of contact now lost contact outside the period.

## [6.19.1] - 2026-12-09

What reader tests of 6.19.0's four reports (on both test installs) read wrong, and two places where the reports were
themselves wrong.

### Changed

- Potentially Blocked is explained by the end of the connection that has the VEN: a connection no rule allows is
  blocked once that end is in Full; when the destination has no VEN, that is the source. The reports said "the
  destination", which is wrong for traffic to an unmanaged host (Illumio Visualization guide).
- Every "switch to Full" action says who does what (the people who manage Illumio list the connections, the service
  owners say which are needed), to write rules for the needed ones first and to switch in batches; none says
  "immediately". The unmanaged-source, pivot-host and cross-environment actions say who does what too; a pivot host
  stays in service.
- The security score's policy part is the share of the connections not blocked that a rule allows: blocking what is
  not needed no longer lowers it. Its line says it reads shares, not amounts, and its lateral part says needed
  management connections count too. Blocked connections are a neutral number, no longer "lower is better".
- The traffic report leads with its critical and high findings, its connections and its Potentially Blocked
  connections, and its opening sentence names them: a reader took more traffic for worse and missed the findings.
- The four reports' first page and their email say in one sentence which numbers got worse and which better since
  the previous period, and name those with no previous number.
- The weekly opening sentence says alerts are counted apart from findings, and the weekly and traffic sentences say
  what Potentially Blocked connections are. The weekly VEN number is "VENs out of contact now".
- The decision tables give each decision's share of connections beside its share of flow records.
- Lateral posture marks every "once all in Full" figure as an estimate and says what it assumes, puts the host pairs
  without a decision beside that table, and says under its findings how they were chosen from the period's
  detections. Lightweight mode's empty detection section says it was not checked.
- Removed hosts are named by the hostname and address the period's traffic recorded ("Fortigate (removed; was
  10.9.8.7)"), not by the end of their id; a multicast address is said to be a group of devices, not a host.
- Ransomware rules are named for the traffic they see; "directory server" is in the glossary; the first page's word
  box leaves out the words a lead number already explains, and explains alerts and findings apart.

### Fixed

- A report whose period was queried from the PCE said in one note that labels were those of the flows' time and in
  another that they were those of the query.
- B005 (policy coverage) gives the share by connections beside the share by flow records; B004 no longer says no rule
  can limit an unmanaged host.

## [6.19.0] - 2026-12-09

Readability for a reader who has never used Illumio, first in the four most-read reports (weekly overview, traffic,
security risk, lateral posture). A reader test on 6.18.4's reports read none of the four right in 30 seconds.

### Added

- A "Terms" section after "how to read this report" explains, in one sentence each, the words of a 28-word glossary
  that the page uses (VEN, PCE, port, Potentially Blocked, Full, Selective, Deny Rule, Provision, pivot host, lateral
  movement, …), and any word those sentences use. Words are read from the rendered page.
- A box above the first page's numbers explains the words the first page hangs on, when it uses them.
- Each lead number has a line saying what it counts.

### Changed

- The weekly overview leads with its critical and high findings, not the alerts sent: "0 alerts" beside a critical
  finding read as "all is well". The number's note splits it into the traffic rules' (the rules the security risk
  report runs) and the VENs'. "Alerts" is now "alerts sent".
- "No previous period to compare with" stands under the lead numbers, not in the data notes.
- "Move the destination hosts to Full" now says to confirm the needed connections with the service owners and write
  allow rules first, then switch in batches, because a connection no rule allows is blocked once switched.
- Shares say what they are shares of: the Allowed share and the security score's measures are of connections; policy
  coverage (B005) and its 30% threshold are of flow records.
- Cross-environment management "connections" were counted as host pairs and are now called host pairs.
- An address that is now one Workload's reads "192.168.20.30 (now TP-PC)", so flows from before its VEN was installed
  no longer look like a second machine.
- Lateral posture says before its numbers when no critical asset is chosen.

### Fixed

- The VEN compatibility finding said "did not pass" over "warning: 1, failed: 0"; its title now matches the counts.
- An empty weekly "lost this period" table beside "1 VEN out of contact" now says when those VENs went quiet.
- A security score part short of full marks printed as full marks (98.9% of 15 as "15 of 15").
- Two sentences read as incidents found ("lateral movement starts with exactly this", "ransomware spreads through
  these ports"); they now say the connections take checking.

## [6.18.4] - 2026-12-09

### Fixed

- Lateral posture report in lightweight mode (6.18.3): a pivot host the inventory lacks was named by what the flows
  called it in the pivots table ("hq-nas-01") but as "Removed workload …57dc8d" in its finding. The finding now names
  the host as its table row does.

## [6.18.3] - 2026-12-09

### Fixed

- Lightweight mode: the detections and lateral posture reports said detections had "no result this time", as if one
  would come. Lightweight mode never makes them: the first page, the XLSX and the email now say this install's mode
  produces none and where to change the mode (the email subject: "lightweight mode, no detections").
- Lateral posture report in lightweight mode: its pivot hosts, critical assets reached and cross-environment
  connections were in its tables, but its first page said there was nothing to act on (the focus list, made without
  them in this mode, gave no findings). They are now its findings, each with its thing to do.
- A report whose period the PCE keeps by the week (traffic older than about two weeks) counts week-long records
  whole, so its numbers include traffic outside the period and can be larger than a report of the same period made
  earlier. The data notes said so; the first page now says it too (traffic reports read from the PCE, and the weekly
  overview).
- Ransomware: a host's explanation said "no traffic kept" for every unprotected service in no list, also on a full
  install where the reason was that the PCE gave no port status, or that collection does not cover the 30 days. It
  now gives the reason the data gives. The report's guide no longer speaks of "three lists" (there are four since
  6.18.2).
- Unmanaged endpoints: the broadcast address of a subnet (such as 192.168.20.255 on a /24) was listed as a host to
  install a VEN on. The inventory now keeps each interface's prefix, and the broadcast address of every network a
  workload is on is left out. Until the next inventory read, addresses are listed as before.

## [6.18.2] - 2026-12-09

### Fixed

- Ransomware: an unprotected service whose port nothing runs on (the PCE's "inactive") and that nobody reached in the
  whole period watched was counted as "cannot tell whether anyone uses it", though both were known. On the test PCE
  that was 1,016 of 1,122 unprotected services. They now have their own list, "Unprotected but not in use", with a
  low finding (no risk today, exposed as soon as something starts on the port). A host's explanation counts them
  apart and names the services in use (it sent the reader to "Fix first" for all 70 of a host's services, 69 of them
  idle); the host profile says the same. Only
  a service without traffic data, or without a port status from the PCE, is still "cannot tell".
- Lightweight mode runs no detector. The detections report no longer lists "no detection first seen this period"
  there: its detection sections say why there are none, and its first page and email say the result is missing
  instead of "nothing to act on". Its alert and delivery numbers, which are measured, stay. The lateral posture
  report leaves its new-detections number out (it showed 0) and says why in its data notes.
- A report's first sentence, when its numbers could not be computed, named them by their internal keys (such as
  `assets_reachable`) with an empty reason "(—)". It now names what is missing in words and points to the data
  notes.

### Changed

- The note on the 6.18.0 counting change gave the time the stored traffic finished being sorted again as the time of
  the upgrade (on the test install 1 h 46 min apart). It now says from when traffic is counted the new way.
- English: the lateral posture sentence says "pivot hosts", as its numbers do (it said "hub hosts").

## [6.18.1] - 2026-12-09

### Fixed

- A report's first page no longer says "nothing needs action" where it should not:
  - the detections report counts its new detections, high or critical first, and points at the detection list;
  - a report whose findings need an analysis that has no result yet (ransomware, lateral movement's exposure and
    focus list, VEN status's tamper analysis) says so, and says that this does not mean there is nothing.
  The HTML, the XLSX and the email say the same, and the email subject no longer says "nothing to act on" for either.
- New connections: with no critical asset chosen, the report no longer shows "into critical assets: 0"; a data note
  says why the number is missing. The note on what is left out no longer says ICMP is (it is counted).
- Unmanaged endpoints: 0.0.0.0, multicast, loopback and 255.255.255.255 are no longer candidates for a VEN install.
  A subnet's own broadcast address (such as 192.168.20.255) can still be listed: the inventory does not keep subnets.
- Lateral posture: the pivot table also lists the hosts that become pivots only once all are in Full, and says how
  many pivots there are now and after.

### Changed

- The notes 6.18.0 added on how traffic is counted are reworded for readers who do not know NetFlow. The caveat
  shown while stored records are sorted again names it as a one-off background task (it read as a wait of that many
  days) and says that numbers on one page may disagree until it finishes.

## [6.18.0] - 2026-12-09

### Fixed

- Network flow data sent to the PCE through Flowlink (NetFlow, IPFIX or sFlow) came back as more records than there
  were connections. NetFlow exports each direction of a connection, and the PCE keeps the destination port only: the
  reply half came back as a record of its own with the ends swapped and the host's own client port as the port (an
  echo; read as stated, an internet address had opened the host's TeamViewer, WinRM or Global Catalog port). And a
  connection a VEN reported came back a second time from the gateway's export (a copy), so it counted twice. Each record
  is now judged by who reported it, which the PCE says in `client_type` and is now stored with the record: a VEN's
  record is always a connection, as the VEN reported it, and a record from an address to itself is never an echo. An
  ingested record of a connection a VEN reported within ten minutes is a copy: the connection counts once, with the
  VEN's counts. An ingested record is an echo when a VEN reported the other way, not blocked, on another port at the
  same time; else when the other way's port is more its host's service (its share of the host's records, then days
  seen; on a tie, a port under 32768, where Linux client ports start, over one above it). Records stored before the
  upgrade carry no reporter and are told by their look (a snapshot with no decision and no process name, which in a lab
  sample was Flowlink's in 577 of 582 records). Echoes and copies stay in the store, flagged, and count in no
  connection, rollup, baseline, detection or new-connection log (which also feeds the SIEM new-connections feed).
  Records stored before the upgrade are judged again after each traffic cycle, about 30 s of each (lab .106: 37 days
  and 1.7M records in 465 s of judging, about 16 cycles); rollups older than the flow retention (35 days by default)
  keep what they had. Gap-filling from the PCE and the crosscheck tool count the same way. An install whose traffic
  comes from VENs only counts as before (NFR SaaS: one hour, 2 935 records, none ingested, no change). On lab .106: 577
  000 of 1.7M stored records are echoes; 14 days of detection went from 1 253 (6.17) to 986, the new-connection log
  from 534 000 lines to 290 000. On lab traffic with a BitTorrent client (40 minutes, 45 000 records), 11 751 copies
  and 6 647 echoes; connections counted from an internet address to a private one went from 8 188 to 1 391, 1 016 of
  them reported by the host's own VEN. Not every echo is told: a connection only NetFlow saw, between two ports that
  are equally a service of their hosts, keeps the direction it was reported in (on 7 lab days, 131 of the 22 482
  counted records from an internet address to a private one were NetFlow-only between two ports above 1023, and
  21 870 came from the host's own VEN), and a record written before the rest of the day showed it to be an echo stays
  a connection. On 14 lab days (966 000
  records) the counted records went from 657 545 to 474 761 and the connections in them from 42.8M to 33.2M, nearly
  all of it NetFlow copies (186 663).
- Process names compare in any case: the PCE says `System`, the expected initiators of port 445 said `system`, and
  every SMB connection from the Windows kernel was an unexpected initiator.
- Direction reversal no longer judges ICMP ("port 0") or protocols whose two ends use one port (mDNS, NetBIOS, NTP);
  new port on a known pair no longer judges ICMP. Half of the reversals on lab .106 were mDNS.
- XLSX columns are sized and wrapped by display width: a Chinese character takes two columns, so a Chinese cell
  sized by its characters ran past its column, unwrapped, and hid under the next cell (78 000 cells in the lab .106
  Chinese reports, none now).

### Changed

- Detections report: each detection says what was seen, in the sentence the home page uses, beside its detector; a
  new section says how each kind seen in the period is judged and when it is not.
- Findings in the unmanaged, lateral posture and rule-based reports name the hosts involved (chips in HTML, a column
  in XLSX), marked when they are the top of a ranking. An internet address on a managed host's admin port gets its
  own why and action.
- New management connection, unexpected initiator and authentication to a non-directory host leave out a destination
  at a public address no workload holds: the far end chooses that port, so it names no service there. On lab .106, 14
  days: 36 such detections, 27 of them a BitTorrent client's peers (on 88, 2049, 3268, 5938, 5985 …), 7 two cloud
  servers reached on port 88, 2 a laptop's SSH to its cloud VMs; every other kind unchanged. Authentication traffic
  to the internet was high; it is no longer judged (none of the 10 was one). A public address the PCE knows as a
  workload (a gateway) is still judged.
- Every report that reads traffic says, in its data notes, where the period's records went: counted as connections,
  the other end's VEN record, NetFlow repeating a connection already counted, echoes; how many connections only
  NetFlow saw (their direction inferred from the ports); and how many records were kept before the reporter was
  stored. Each part is counted on its own and they add up to the records kept (the PCE's records once merged by
  key); records in none of them would be said. The counts are of all records, not this report's filter, over the
  reports' own window (the records seen during the period), so with no filter the counted part is the report's flow
  count; a period reaching past the flow retention is counted from where the records start.
- Echoes are told by the days of ports a store holds: with one day of lab traffic, 23 697 records counted and 1 131
  echoes for a day that, with three days or more before it, had 14 082 and 10 751 (13 926 and 10 910 with seven or
  fourteen). A report whose period has NetFlow records, from a store holding fewer than three days of ports (just
  installed or cleared, or a short on-demand pull), says its numbers may run higher.
- A finished backfill has its days judged again with every day's history, as the days kept at an upgrade are, so a
  store filled by a backfill counts as an upgraded one does (on 14 lab days judged day by day, again: 50 to 80
  records a day of the first three changed, none after).
- Days whose records were past the flow retention at the upgrade keep their old rollups and new-connection log: a
  report reaching into them says that part is the old count, and no previous period starts there.
- Numbers counted the old way are not compared with. The flow store records when the counting changed for the traffic
  it held and when it had judged all of it again; detections, daily lateral snapshots and the key numbers of reports
  made before then are no previous period, and the report says so and since when. While days are still being judged,
  a caveat under the conclusion says how many, and a period with such days is no previous period either. Reports'
  key numbers carry the counting they were made by, so clearing the collected data (which rebuilds the flow store)
  does not make old numbers comparable.
- A detection that ended and was seen again was listed twice on the home page's focus list; it is listed once, from
  its most severe sighting. The lateral posture report merges findings that read the same, naming every host involved,
  so a repeat no longer takes one of its five places.
- The installation guide says what 6.18.0 changes in the numbers, what reports say while the store is judged again,
  how to start from a clean store instead, and not to put a gateway's WAN address on a PCE workload when using
  Flowlink.

## [6.17.3] - 2026-12-04

### Changed

- 6.17.2 stopped alerting on every PCE `warning`; the owner wants a busy PCE alerted once it is close to full. A
  `warning` whose only causes are node CPU, memory or disk readings, each below 90%, passes the health check: no
  alert, no failing streak, shown on System › PCE connection in the warning tone with the reading. A reading at 90% or
  more fails the check and is alerted after two checks in a row, as is every other `warning` (a PCE notification, an
  unreachable node, replication lag, a degraded service, an application metric, or no cause found) and `critical`.

## [6.17.2] - 2026-12-04

### Changed

- A PCE reporting its health as `warning` no longer counts as a failed health check, so it raises no alert and starts
  no failing streak; only `critical` (and an unreachable or unreadable PCE) does. (Narrowed in 6.17.3.) The lab PCE stayed at `warning` for
  hours with one node at 80-82% memory and sent a HIGH alert every hour, while it kept answering the API and
  collecting. Per the PCE documentation, `warning` also covers a node unreachable in a multi-node cluster, database
  replication lag over 30 seconds and a degraded required service: these are now shown on System › PCE connection
  only. `critical` is a required service missing.

### Fixed

- A failed PCE health check now says what is wrong even when the PCE attaches no notification: it lists the
  non-normal CPU, memory, disk, services and metric readings of the PCE's nodes and application groups, in the PCE's
  own field names (for example `pce memory warning 82%`). System › PCE connection shows them under the health row,
  which reads in the warning tone for a PCE at `warning`.

## [6.17.1] - 2026-12-01

### Fixed

- Detection stopped running when the PCE rated a service with a wide port range as a high-risk admin service. The
  PCE reports such a service once per port (a lab RMM service on UDP 40000-41000 gave 1,065 management ports), and
  the detection query joined every port with OR, which SQLite refuses past a depth of 1,000 ("Expression tree is too
  large"). Every port, address and filter list is now written as IN lists per protocol and balanced OR trees, so no
  list length reaches that limit. Traffic collection itself kept running; detection catches up on the missed window
  on its next run.

### Changed

- A PCE high-risk admin service with more than 16 port/protocol pairs is left out of the management ports. A wide
  range overlaps the operating system's ephemeral ports, so ordinary high-port traffic would count as management
  traffic. Settings › Lateral movement names each service left out and how many ports it has; a port can still be
  added there by hand.
- Tests that compared against a fixed date now pass a fixed "now", and the install tests find packages installed
  for the user.

## [6.17.0] - 2026-11-27

From the 6.16.1 UI evaluation (alongside 6.16.2's fixes); the owner chose each behaviour below.

### Added

- Alerts: the severity numbers above the list are filters. Clicking 嚴重, 高, 中 or 低 lists only that severity;
  clicking it again clears it. The numbers and the sentence above them stay the period's totals.
- Alerts: repeats are grouped. Alerts of one rule about one host within one clock hour (in the display time zone)
  are one row marked ×N, which expands to each alert; the row opens the newest. "N alerts" above the list still
  counts alerts. Host pages and a host's alert list are not grouped.
- Alerts: the period, category, "only new", severity, page and selected alert are in the address, so a reload or
  a shared link shows the same view.
- Keyboard: a list's rows are one stop for Tab; the arrow keys move between them and Enter opens one. The
  quarantine and VEN 總覽 confirmation cards take focus when they open, close with Escape and give focus back. A
  "skip to main content" link comes first on every page.
- Leaving a page from the navigation with unsaved settings asks first, and so does closing the browser tab.

### Changed

- Every time on screen is in the time zone set in System › Display, as reports and emails already are, and is
  written one way: 2026-11-27 13:54 (24-hour). Before, the console used the browser's zone and its own format. The
  rule-schedule editor still plans in the browser's zone, as before.
- Form fields, segmented controls and secondary buttons have darker borders (3:1 against the page) so they can be
  told apart; card lines are unchanged.
- Error and result messages are announced to screen readers; unlabelled fields have names; disabled buttons no
  longer show the busy cursor; motion is off when the system asks for reduced motion.

### Fixed

- Narrow windows: the alerts page, an alert, a host page and the rule schedules no longer scroll sideways at
  phone width; below 1100 px, opening an alert brings its details into view.
- Host names break only after a "." or "-", not in the middle of a word. Short status labels no longer break.
- A button that saves or deletes cannot send its request twice. VEN 總覽 and the SIEM DLQ search ask the server
  once typing pauses, not on every key.
- Deleting a report sends the time it was made, so a newer report that reused its id is never deleted in its place.
- Raw values shown to users now have words: a ransomware service's port state, and why a rule schedule's run was
  held or failed.

## [6.16.2] - 2026-11-27

### Fixed

Found by a UI evaluation of 6.16.1 (two of them reproduced on a running console).

- Reports › Schedules: editing one schedule and then clicking another one's "Edit" kept the first schedule's fields
  in the form; saving then wrote them over the second schedule. The editor now opens for the schedule it is given,
  and while it is open the list's run, edit, delete and on/off controls are disabled.
- Notification channels: an email recipient list could not be typed. Enter, comma and space were removed as they
  were typed, so a second address ran into the first. The box keeps what is typed and is split into addresses
  when saving or testing. SIEM: a space could not be typed inside a CA path; host and path are trimmed when saving or testing.
- Critical severities and failures were shown in neutral grey: the lateral movement and attention lists' "Critical",
  failed reports and schedules, a failed alert delivery, and a failing or full SIEM forward. They now use the
  critical colour, and a medium detection the medium colour, as everywhere else. A new gate fails the build when a
  page uses a colour name the stylesheet does not define.
- English product words inside section titles, KPI labels, table headers and navigation groups were shown in
  capitals ("POTENTIALLY BLOCKED", "FULL", "DRAFT"). Labels keep the case they are written in; their size is
  unchanged.
- Raw values on screen: an alert's evidence showed `potentially_blocked`, VEN overview `applied`/`syncing`, a host's
  ransomware table `unprotected`; they use the words the reports already use. A schedule's error no longer ends
  with the internal field name (`schedule.day_of_month`): it is shown next to that field, and an error about a
  field the form does not show stays at the bottom, so none is lost.
- Deleting one report, schedule, custom report, known detection or tamper note now asks to confirm first, as
  deleting several reports already did.
- Tests: the narrow-width overflow check measured the page, which never scrolls sideways; it now also measures the
  content area, where overflow happens.

## [6.16.1] - 2026-11-27

### Fixed

Found by a second review of 6.16.0, before any of it was relied on.

- Reports: an error while a report's email was being put together, or while its key numbers were being kept, left
  the report at "Sending…" until the next restart. The first is recorded as a failed send; the second no longer
  stops the email.
- Reports: numbers known to be of a part of a period are never the next report's "previous period": a policy usage
  answer with truncated windows, a readiness answer still at the PCE's row limit, a weekly overview whose events or
  alerts were not all collected, a custom report over a gap.
- Readiness report: a connection first seen exactly where a busy day is split was counted in both pieces.
- Alerts: the check on the schedules' reports could mark a report it had not read, when the report it read was
  deleted and a new one was given its id within the same evaluation.

## [6.16.0] - 2026-11-27

### Added

- Alerts: a new built-in system rule, "Scheduled report not delivered". A schedule's report that was not made, or was
  made and not emailed (the send failed, the SMTP channel is off, or the service stopped while sending), raises one
  alert when it is over. Before, this showed only on the Reports page. An upgrade adds the rule and starts from the
  reports made after it; a report asked for by hand is not alerted on.
- Reports: the key numbers of every finished report are kept apart from the report. "Compared with the previous
  period" no longer disappears when the earlier report is deleted or aged out. Where a report cannot compute the
  previous period itself (its data is no longer kept) and the numbers were recorded then, they are used, and the
  data notes say so.
- Reports: a monthly schedule can cover the previous whole calendar month instead of a number of days. A report of a
  whole month is compared with the month before it. A weekly schedule with 7 days already covers the 7 whole days
  up to yesterday.
- Reports: the settings panel says how long the last report of that kind took, when it took two minutes or more.

### Changed

- Reports: the queue has two lanes. The policy usage and readiness reports, which ask the PCE to recompute the
  draft (24 minutes for a month of policy usage on the lab), are made in their own lane; every other report is no
  longer held up behind them. There is one more background job, "Reports (PCE recompute)".
- Readiness report: a period whose draft recompute passed the PCE's 50,000 rows gave a part of the answer, marked as
  capped. It is now read a UTC day at a time and added, each connection once; the report says how many queries that
  took. Such a report takes about a minute a day of its period.

### Fixed

- Reports: a service restart while a report's email was going out left it at "Sending…" for good, and the page kept
  polling. It is now marked as interrupted: whether the email went out is not known.
- Reports: a report left unfinished by a stopped service is started again once; the second time it is failed instead
  of being started at every restart.
- Tests: two tests used fixed October dates and began to fail on 2026-11-25, when those days passed the default
  retention. They no longer depend on the day they run.

## [6.15.4] - 2026-11-24

### Added

- Reports: removing a report writes a line to the log saying which report and who removed it, and the daily
  retention says which reports it removed and why. Before, a removed report left no trace at all.
- Cross-check tool: when the unmanaged endpoints numbers differ, the finding says which addresses part and how. The
  PCE names the workloads of old traffic as they are now, so a workload deleted, re-paired or created since moves
  its peers in or out. The finding stays inconsistent.

## [6.15.3] - 2026-11-24

### Fixed

- Reports: the card whose settings are open was meant to be outlined, but the outline named a colour that is not set
  there, so nothing was drawn. It is marked in the accent colour, and the settings panel carries the same colour on top.
- Reports: the settings panel's title was set as a small capitalised label; it is set as a title.

## [6.15.2] - 2026-11-24

### Fixed

- Reports: the settings to make a report opened inside its card and spread onto the next one. They open in a panel as
  wide as the page after the card's row; the optional filter is folded until it holds something.
- Reports: a produced report is titled by its kind, with when it was made under it; the conclusion follows in small
  print. The status label no longer wraps.

## [6.15.1] - 2026-11-23

### Fixed

- The detections and lateral movement reports named a host the inventory does not hold (an unmanaged Workload)
  "Removed host"; they name it as the flows and the workbench do.
- The detections report's rule rows no longer carry the rule's id, and its severities are one column, so the delivery
  columns fit the page.

## [6.15.0] - 2026-11-23

### Changed

- Rule schedules change the Draft only, unless "Provision when the time comes" is selected (off for new schedules).
  A Draft-only schedule writes the rule's enabled flag to the Draft once when its time comes, never provisions, is not
  held by someone else's pending Draft, and does not write over a manual change made in the PCE since. Its note is
  written to and cleared from the Draft only. One Rule Set takes one mode: a schedule of the other mode is refused.
  Existing schedules, and those brought over from 5.x, keep provisioning as before.

### Added

- Report "Detections and alerts": the period's detections by kind and host, a ranked list, the detection-category
  alert history with delivery outcomes, and undelivered alerts. It reads only what this install stores.

## [6.14.2] - 2026-11-23

### Fixed

- 6.14.1 kept the host's tag whole by cutting short names (on .106 "Fortigate" read "For…"). The tag now moves to the
  next line when the name and the tag do not fit side by side; a name is cut only when it alone is wider than the list.

## [6.14.1] - 2026-11-23

### Fixed

- The investigation page's side column cut a host's "unmanaged Workload" or "IP address" tag to an ellipsis beside a
  long name. The name gives way now and the tag is drawn whole.

## [6.14.0] - 2026-11-23

### Removed

- VEN Overview no longer changes VEN enforcement modes: the dialog, its preview of what each host would block and the
  `/api/fleet/enforcement/*` routes are gone. The traffic reporting rate increase stays, and the action history still
  lists past enforcement changes with their modes before and after.

### Changed

- Enforcement modes are named, not paraphrased: Idle, Visibility Only, Selective, Full, in both languages, on every
  page and report table. Sentences that explain what a mode does are unchanged.
- Ports name their protocol everywhere they are shown (workbench, filter chips, host pages, quarantine, alert evidence,
  predicted and lateral views): 443/TCP, not 443/6.
- The investigation workbench and host pages tag an unmanaged Workload and an IP address; a managed Workload has no
  tag.
- Report cards no longer say "Basic mode". A report that queries the PCE when made says so.

### Fixed

- An unmanaged Workload was taken as managed because it has an href: its host page said it was no longer in the
  inventory, reports called it removed, and the workbench offered to quarantine it. The inventory, then the flows'
  managed flag, now decide.
- The lateral movement report, where traffic is not collected every cycle, said only that no detections appeared; it
  now says detections need alert or full mode.
- A report filter on a port with any protocol printed it as TCP.
- The write key's hint said it was used only for Rule Hit Count; quarantine, rule schedules and the traffic rate
  increase use it too.
- An unknown `/api` path answered 405 to a POST; it answers 404.

### Added

- `python -m illumio_ops.crosscheck`: checks events, event-rule alerts and report numbers against the PCE's own data
  (read-only; the draft recompute the reports themselves use). Design: `docs/superpowers/specs/2026-11-20-v6-crosscheck-design.md`.

## [6.13.0] - 2026-11-22

### Changed — the alert rules page

- One page for the rules: an event table, a traffic table and a table of detection and system checks. Each row shows
  its full condition, what it leaves out, the threshold in words, an off / record only / notify control and its
  recent activity. Search filters the rows shown.
- Event and traffic rules are made and edited in one four-step form above the tables (what to watch, condition,
  threshold, how to alert). Saving refuses when someone else changed the rule meanwhile.
- Event conditions are picked from the event catalog by category, with search across categories and an action
  filter; patterns and types outside the catalog are typed in a box and kept in their order. Severity and result
  controls appear only where the catalog says they matter.
- Traffic conditions show source, destination, ports and decisions first; the other fields sit under "More
  conditions", which opens by itself when any of them holds a value.
- A new rule can start from any of the 17 built-in event and traffic rules (named "… (copy)"). Each built-in rule
  says in one sentence what it watches for, written from Illumio's documentation. A built-in rule that differs from
  its default is tagged and can be restored to it; the restore is saved only with Save.
- Detection and system rules keep their own forms. Old `/alerts/rules` links for event and traffic rules lead to the
  new page; the scenario list keeps only the detection and system groups.

### Fixed

- The condition editor keeps every field and port as stored: ports without a protocol, with another protocol
  number, protocol-only and port -1 now have a written form and read back unchanged (a bare port still means TCP).
  Report filters use the same editor and benefit too.
- The alert email had no layout since 6.0.0 (a heading and a plain list, so it read as plain text). Each alert is now
  a card with its severity in words and colour, the time and caveats, and what to do next, in the report email's
  colours. Telegram's subject line is bold.
- The event catalog lists `system_task.inactive_ven_cleanup` and the two inactive-VEN-cleanup schedule events; the
  lab PCE sent the first 50 times in a week and the picker could not offer it.
- Readiness: when the draft recompute stops at 50,000 rows, the "Potentially Blocked" number says it is a floor where
  it is read, not only under the table.

## [6.12.5] - 2026-11-17

### Fixed — follow-ups from the text review

- Readiness: the finding about the D and F apps named the highest-scoring app of all, often an A or B app. It now
  names the highest-scoring D or F app.
- Audit: "Failed sign-ins followed by a high-risk change" named only the users of the newest 1,000 changes while its
  title counted all of them. The users named now come from every such change.
- The PCE's ransomware service list is called "ransomware-risk services" everywhere (ransomware report, host page,
  lateral movement page, the security risk report's ransomware part). It was "high-risk services", though it holds
  medium and low ones too; the parts that count only critical and high ones say "of critical or high severity".
- Rule usage: no change in what is counted. A rule hit in the period and deleted since stays among the rules hit (the
  label says so since 6.12.4); the code comment that said otherwise is corrected.

## [6.12.4] - 2026-11-17

### Fixed — text that said more than the code does

Every user-visible sentence added or changed since 6.7.0 (547 keys) was checked against the code that fills it; 134 were
reworded to say only what is computed. The ones a reader would notice:

- "Mark as known" is now "Stop notifying for this kind": a marked kind is still recorded and listed, only not sent.
  The guidance under each detection points to it by that name and no longer says the kind will not alert again.
- The enforcement modes read "Blocking what no rule allows (Full)", "Blocking only what a Deny Rule names
  (Selective)", "Not blocking (Idle)". Full was "blocking everything".
- Draft predictions read "would be blocked", not "blocked".
- The readiness and maturity factor that counts Selective as half says so; grade descriptions give the score range and
  the factor that loses the most points instead of describing every host; "Ready" no longer advises a move to Full
  (it is shown only when every host is already in Full); the scores table says it is ordered by name.
- Detection guidance and findings no longer state causes the code does not know ("usually a scan", "a weaker
  environment", "the password was guessed").
- A gap count in "before you read the numbers" counts overlapping gaps once; a share of users under 0.1% is said so,
  not printed as 0.0%; a VEN out of contact for less than an hour says so instead of "1 hour".

## [6.12.3] - 2026-11-15

### Fixed

- 6.12.2 did not do what it said: the missed-heartbeats event names a VEN, and the alert needs that VEN's workload,
  which was not looked up — on the lab box the alert still listed no host. The VENs an event names are now matched to
  the inventory's workloads when alerts are evaluated; a VEN the inventory does not hold still gives its host name.

## [6.12.2] - 2026-11-15

### Fixed

- A "VEN missed heartbeats" alert names its host. The PCE's event carries the VEN under its notifications, where it
  was not read, so the alert said that an event had occurred and not on which host (lab: the alert for a VM whose
  network card was disconnected listed no host).

## [6.12.1] - 2026-11-15

### Fixed

- The built-in rule "VEN missed heartbeats" fires on each occurrence. It asked for three events in 30 minutes, and the
  PCE sends one event for a VEN that stops answering (lab: a VM's network card disconnected for 30 minutes gave one
  event, 17 minutes in), so one VEN losing contact never raised it; the operator heard an hour later, from "VEN
  offline". The cooldown (60 minutes) and the rate limit are as before. On an upgrade a heartbeat rule still as the
  pack made it is changed the same way (settings schema 15); one the operator changed is left as it is.

## [6.12.0] - 2026-11-14

### Added

- A report table sorts by its column headers on screen: ascending, descending, then the report's own order. Numbers
  sort as numbers and times as times; a cell without a value is last either way. Paper keeps the report's own order
  and its first ten rows whatever was clicked. A table that lists part of its rows says that sorting orders those rows
  only.

### Fixed

- On paper a wide table's title (nine columns or more) is on the page of its table; it was left at the foot of the
  page before, twelve times in the sample reports.
- Investigate, filling a gap from the PCE: a gap that crosses a UTC midnight is asked a day at a time. Asked whole, the
  PCE answered with one record per connection holding both days' counts, which replaced the stored row of the first
  day and left the second day's beside it — the second day counted twice. (The predicted-block recompute is one query
  and counted nothing twice; its window now ends before a UTC midnight instead of on it.)
- The rule form's event types are one pattern per line. They were one comma-separated line, so editing a rule with a
  regular expression that holds a comma (`{1,3}`) cut the pattern in two without a word.

## [6.11.3] - 2026-11-14

### Fixed

- The application database's connections are closed when their block ends. They were left to Python's cycle
  collector, so the service held files open it no longer used (31 after 80 requests, measured), under a limit of 1,024
  open files. The numbers a page or report shows are unchanged.

- SIEM syslog over TCP and TLS: a live connection on a file descriptor numbered 1024 or above was read as closed by
  its peer, so every record after the first dropped the connection and reconnected (`select()` refuses such a
  descriptor; `poll()` is used instead). An install under the service's default limit of 1024 open files never has such
  a descriptor; the test suite did, which is where it showed.
- Three tests that failed now and then asserted before the answer they were about had arrived (the alert note, the
  rule set search) or met the defect above (TLS syslog). They wait for the right thing now; none was given a retry or
  a longer timeout.

## [6.11.2] - 2026-11-14

### Fixed

- Moving hosts to another enforcement mode (the VEN overview): the sentence to confirm names what the preview showed.
  To Selective it is the Deny Rules checked in the PCE, to Visibility Only the hosts; it asked to confirm "the
  Potentially Blocked connections" for every target, though only the Full preview shows them and only Full blocks them.

### Changed

- Two names say Full: the readiness report is "Readiness for Full" (was "Enforcement readiness"), and the security risk
  report's chapter is "Progress to Full" (was "Enforcement progress").

## [6.11.1] - 2026-11-14

### Fixed — Selective was counted and described as Full

- A Potentially Blocked connection is blocked only once its destination is in Full enforcement; a host in Selective
  blocks only what a Deny Rule names. The product said "blocked once enforcement starts" and counted Selective hosts
  as enforced. Now:
  - the security risk and app summary key number is "Managed hosts in Full enforcement": Full hosts over managed
    hosts (it was Full and Selective together), with a line saying how many are in Selective. The last column of the
    "enforcement mode by app" tables (security risk, VEN status) is the share in Full. **These numbers are lower than
    an earlier release's wherever hosts are in Selective.** The maturity and readiness scores are computed as before
    (a host in Selective counts as half); their explanations now say so;
  - every sentence explaining Potentially Blocked says Full; five findings no longer advise "Selective or Full" for
    traffic only Full blocks; the first thing to do reads "move the hosts that are not yet in Full to Full";
  - "once enforced" in the lateral movement and readiness reports and pages reads "once all in Full" / "to Full"
    (what they compute did not change).

### Changed

- One name: "Potentially Blocked", in both languages, wherever it names the decision or the traffic that has it
  (labels, columns, chapter and table titles, key numbers, conclusions). The plain-language paraphrases beside it are
  gone; the sentences that explain it stay.
- A detector scenario (and the bandwidth and volume scenarios) says what fires it in its first sentence; exceptions
  and prerequisites are on a second, smaller line. No condition was dropped.

## [6.11.0] - 2026-11-14

The alert rule form (docs/superpowers/specs/2026-11-11-v6-purpose-led-ui-design.md §10). No rule, no evaluation and no
built-in rule is changed; a rule the short form saves is the one the full form saves for the same values.

### Added

- "New rule" starts from a list of scenarios in four groups — the 11 categories of PCE events, the three traffic
  thresholds, the 21 detectors, the 6 checks of this system — each with a sentence saying what makes it fire and the
  rules that already cover it (a link opens the rule). Event rules that name events by `*`, `a|b`, a regular
  expression or a type the catalog does not list are in a list of their own, under no category.
- A scenario opens a short form: a name, the events to tick (by description, not by type string) or the threshold,
  and whether to notify, with the notification channels that are on. Every other field is under "Advanced", which is
  open whenever one of its fields holds a value other than the default.
- Ticking exactly the events of a built-in rule brings that rule's settings whole (status, threshold, cooldown, rate
  limit, severity) and says so; anything else starts at "on each occurrence".
- The full form is still there ("Open the full form without choosing a scenario"); editing a rule opens it, as before.

## [6.10.1] - 2026-11-14

### Changed

- Every report that counts traffic over a period of days that are not UTC days says, in its data notes, that traffic
  counts use whole UTC days, so the first and last day may include a few hours outside the period (the lateral
  movement and unmanaged endpoints reports said it; now also traffic, security risk, network inventory, app summary,
  new connections, readiness, policy usage, the weekly overview and a custom report with a flow section). A period of
  whole UTC days no longer carries the note.

## [6.10.0] - 2026-11-13

What a report holds (docs/superpowers/specs/2026-11-11-v6-purpose-led-ui-design.md §9.2).

### Changed — numbers that are computed differently

- A share counts only the flows the PCE gave a decision for (Allowed, Potentially Blocked, Blocked). Flows with no
  decision — connections neither end has a VEN for, or that a VEN recorded without one — are left out of every
  share and have a chapter of their own, "Traffic that can only be watched"; the first page says how many there are,
  by flows and by connections. This changes, in the security risk report: the maturity score (its policy, lateral
  and managed parts), connections allowed by a rule, connections from unmanaged sources and management-port
  connections not blocked; in the app summary: connections allowed by a rule; in the readiness report: the remote
  management factor. A score made by 6.10.0 is not comparable with one an earlier release made.
- Findings rules that count what was not blocked (B001, B006, L002, L005, L007), unmanaged source activity (B004)
  and policy coverage (B005) count decided flows only. Rules about whether something happened are unchanged.

### Added

- Weekly overview: alerts, VENs, traffic, new connections and policy provisioning of the period on one page, each
  pointing to its own report, and what to do first. Where the installation keeps no traffic it asks the PCE; when
  that fails only the traffic chapters say so and the rest is made.
- The security risk report compares its maturity score and its share of enforced hosts with the previous period,
  once a daily snapshot knows which hosts were managed (from the first day after this upgrade).

### Changed

- Rule Hit Count is a chapter of the policy usage report. The report is made whether or not Rule Hit Count is on;
  the chapter then says why it has no counts. A schedule for the old report becomes one for policy usage (at most
  30 days back; one that is then the same as another is kept once), said once in the service log. Reports the old
  type made stay listed.
- The security risk report keeps coverage, uncovered traffic (with the ports that have a gap), enforcement modes,
  what enforcement would block and the traffic that can only be watched. Ransomware protection is one number
  pointing to its report, lateral movement one sentence pointing to its report, and users and processes are a
  chapter of the traffic report.

### Fixed

- Traffic read from the PCE was counted wrongly wherever a query window crossed a UTC midnight. The PCE keeps
  traffic by UTC day and answers such a window with one record per connection holding both days' counts (lab 26.2
  and SaaS 26.30). The windows of collection, backfill, the daily re-read, a report's own read of the PCE and rule
  usage now stop at UTC midnight (a workbench query's gap fill and the predicted-block recompute send one window
  and are unchanged). What it changes:
  - a report made from the PCE (lightweight mode, or a period older than the traffic kept) in a display time zone
    other than UTC counted the period's inner days twice: connection counts were about double. The numbers of such
    a report made by 6.10.0 are about half those an earlier release made, and are the PCE's;
  - rule usage (the policy usage report), in such a zone, counted the first day and little of the others: its hits
    and "no rule" connections were too low;
  - collected traffic (advanced and full mode) held about 1.4% more connections a day than the PCE (lab, one day
    compared): the hour ending at midnight brought part of the next day. Days already collected keep their counts.
- The PCE keeps traffic older than about two weeks in records of a week (Monday to Sunday), holding the week's count.
  A report read from the PCE whose period holds such records says so in its data notes (they are counted whole), and
  the weekly overview gives no previous period when that period is kept this way, instead of a week's count compared
  with seven days.

## [6.9.0] - 2026-11-12

How a report reads (docs/superpowers/specs/2026-11-11-v6-purpose-led-ui-design.md §9.1). No key number is computed
differently.

### Changed

- A report's first page is for the reader who stops there: the conclusion, what to know before the numbers (a gap in
  what was collected, days of the archive that could not be read), three lead numbers each with its change from the
  previous period and which way is better, and the three things to do first. Findings whose advice is the same action
  are one thing to do, naming the findings it addresses.
- Findings are cards — what happened, why it matters, what to do — and every rule that fired is one (the flow reports
  showed the first five; the security risk report only the critical and high ones). The closing rules chapter lists
  only the rules that could not be evaluated, and the first page says so instead of "nothing to act on".
- "How to read this report" — how it is worked out, the data notes, the chapters with nothing this period — comes last.
- On paper a table lists its first ten rows and says how many there are and where the rest is; a card is never split
  across pages; no page is left blank by a forced break.
- A host named in a report's table is a link to that host's page, landing on the section the table is about, where
  the console's address is set.
- A policy decision is said in plain words beside the PCE's own, on the console and in reports: "Allowed (a rule
  allows it)", "Potentially Blocked (blocked once enforcement starts)". Report tables say an enforcement mode the way
  the console does.
- The report email is the first page: conclusion, what to know, three numbers, the three things to do, the link.
- The templates page lists the common reports first (security risk, VEN status, new connections, audit), then the
  rest; a report's group is a tag on its card.

## [6.8.0] - 2026-11-12

The second stage of the purpose-led interface (docs/superpowers/specs/2026-11-11-v6-purpose-led-ui-design.md §4, §6):
alerts are the way in, a host is where they lead.

### Added

- Every alert lists the hosts it is about, each a link to that host's page landing on the section the alert is about:
  the VEN's state for an offline, missed-heartbeat or suspend alert, the tampering record for a tampering alert, the
  connections for a detection or a traffic alert. A rule that fires on a count (missed heartbeats, failed sign-ins)
  lists the hosts of the events that fired it; a traffic rule lists both ends of its top connections. Alerts stored
  before this release are given their hosts at the first start where they can be read from what the alert kept.
- Quarantine has a page: the hosts that carry the quarantine label now, who put it on and when, releasing one after a
  confirmation, and the record of quarantines and releases. It needs no write key to read.
- The VEN overview is the way in to hosts. Its search finds a host by part of its name, one of its addresses, a
  label's value, its operating system or its VEN version; quick filters list the hosts with alerts in the last 7
  days, the hosts that lost contact and the hosts in quarantine, each with its count. An address with alerts that the
  PCE does not manage is named under the list, and a searched address the inventory does not hold is offered as the
  unmanaged address it is. The inventory keeps each workload's interface addresses for this (filled at its next
  read). "Hosts" is no longer an entry of the navigation: `/hosts` without a host leads to the overview, and a
  host's own page is reached from it, from an alert or from a report.
- The host page of one host: a first sentence of what it comes to (mode, VEN contact, alerts of the last 7 days,
  quarantine), the alerts about this host, and sections a link can land on.
- The alerts page can be narrowed to one host (`/?device=<key>`).
- The detection page has a table of contents.

### Fixed

- An alert on a system task's event — a VEN going offline, missed heartbeats — did not know which host it was about:
  the PCE names the workload under the event's resource changes, and only events sent by a VEN were matched to a
  host. Found by stopping a VEN on the lab: the offline alert fired and named no host. The event's own workloads are
  now its hosts, one or several.

### Changed

- The navigation is in five groups by what a page is for: Watch (alerts, alert rules, reports), Hosts (VEN fleet,
  quarantine), Analyse (detection, investigate), Automation (rule schedules), Settings (SIEM, system). No
  address changed.
- "Unprocessed" is replaced by "new": an alert is new until the alerts page has been opened, nothing has to be marked.
  The badge in the navigation counts new alerts, the list marks them, and the page keeps its own measure while it is
  open. `GET /api/shell/status` answers `new_alerts` in place of `unprocessed_alerts`.
- The alerts page says in one sentence what the period comes to.
- The side panel of the alerts page and an alert's own page show the same body and the same actions; quarantine opens
  from the alert itself on both.
- "Mark known" is named for what it does: "Stop alerting on this".
- One name for each place: "Investigate" (was also "workbench"), "Detection page" (was also "lateral movement page"),
  "Notification" (was "Delivery"), "What the PCE console does not show" (was "what the vendor's tools do not show").
- Enforcement modes are said in plain words with the PCE's term beside them: "Recording only (Visibility Only)".
- Detection page: the reach ranking, the label summary, the footholds and the initiators start folded; arriving at
  one from the table of contents opens it.
- Investigate page: a row's exclude and open-host marks show when the row is pointed at or reached by keyboard.
- Host names everywhere are links to the host page (detection, investigate results, alert evidence, VEN fleet).

## [6.7.0] - 2026-11-11

The first of four stages of the purpose-led interface (docs/superpowers/specs/2026-11-11-v6-purpose-led-ui-design.md):
one set of presentation rules on every page. What the pages do and what they show is unchanged.

### Changed

- Every page says in one sentence under its name what it is for.
- A state (severity, delivery, mode, running) is a tag with a fill and no frame, always on one line; it no longer
  looks like a button. "Recorded only" on an alert is said in words, not as a tag.
- Links are drawn in ink with an underline. Orange is kept for the one main action of a region and for where you are.
- Checkboxes are drawn by the page. What takes effect the moment it is pressed (a rule's enabled and notify, a report
  schedule's enabled) is a switch that shows whether the change was kept, and goes back with the error when it was not.
- A choice of one among a few (alert categories, flows or events, the tabs of a page) is one segmented control. The
  alerts page's "only unprocessed" is one of these instead of a checkbox.
- Times, figures and host names are in the reading face with digits of one width. Monospace is kept for values to
  copy: an address, a port, a certificate.
- Why quarantining an Idle or Visibility Only host has no effect is written under the button, not inside it.
- Long explanations start closed (the built-in rules of the alert rules page, the SIEM page's introduction, how the
  VEN overview decides online and offline). What changes how numbers are read — a gap in the collection, a limit, a
  mode that is missing — is never folded away.
- The host page says a gap in the collection once, at its head, instead of once in every section.
- An empty list of produced reports says where to make the first one.
- "Evaluate now" sits beside "New rule" above the rule list instead of in a card of its own; the rule list's state
  column is drawn only when a rule has a state.

### Fixed

- VEN overview: the row of actions above the host list covered the table's head by 12px.
- The blocks of a page keep one distance; cards no longer touch (VEN overview, host page, detection page).
- Column headings stay on one line. A long host or rule name wraps inside its cell, whole.
- The button that opens the quarantine dialog carried the dialog's orange frame.
- Buttons are one size wherever they sit, and as wide as their words (the detection page's were as wide as the card).

## [6.6.1] - 2026-11-11

Found by generating every report on both installs after 6.6.0.

### Fixed

- Lateral posture and new connections reports on an install that keeps traffic and archives it: since 6.3.0 the
  30 days of baseline before a report's period counted when deciding whether to read the archive, so with the
  default retention (35 days of traffic) every weekly report was built from a throwaway store with no baseline and no
  daily snapshots. It read 0 pivot hosts, 0 cross-environment connections and 0 new connections. A period the store
  keeps is read from the store again.
- A period that really is read from the archive builds its baselines from the archived rows (before: none, so no
  connection was new and the exposure graph was empty).
- Reports built from traffic pulled when the report is made (lightweight mode) or read from the archive no longer
  say "Baseline 0 of 30 days" beside numbers that rest on the baseline they just loaded.
- Ransomware report with no kept traffic: the single list is one row per service with the number of hosts it is
  unprotected on, the most severe first (before: a row per host and service in host order, the first 100 of 1,808 on
  one PCE), and the guide, the data note and the glossary no longer speak of three lists that are not shown.

## [6.6.0] - 2026-11-11

Report content: a report reads from its title to its end with no optional setting made; shorter; easier to scan.

### Changed

- A part of a report that an unset optional setting, an analysis not yet run, or an unsupported PCE takes away is
  left out — its key number, its section, its table column — and one data note says what is missing, why, and for a
  setting where to make it. Before, such parts were panels reading "not computed" and the opening sentence read
  "could not be computed". Lateral posture (critical assets, admin groups, exposure), ransomware (no analysis: the
  title and the reason; no kept traffic: one "unprotected services" list in place of three empty ones), security
  risk, app summary and VEN status.
- A section that was computed and holds nothing gives up its panel and becomes a line in a closing section "Nothing
  to show this period". A table column blank on every row is not printed.
- A key number with no previous period prints nothing under it; the data notes say once that there is none.
- The closing "rules" section of the traffic, security risk, network inventory and app summary reports lists only
  the rules the summary's findings do not already show (those five no longer appear with their rule ids).
- Long lists: the HTML prints the rows that matter and the XLSX holds them all — the ransomware per-service table
  (services that lower a score), the unmanaged endpoints report (the count of every address, the first 20 public
  ones). With no XLSX made, the HTML keeps its rows. New-connection findings are one per service, with a count.
  Rule hit count gives the number of pending items and points to the policy usage report.
- Presentation: a share column draws a bar beside its number; two narrow tables share a row; an action every row
  repeats is said once above the table; the readiness scores are a verdict table and a table of what each rests
  on; each part of the maturity score shows its share of full marks; the traffic report draws connections per day
  and says what the PCE's Unknown decision is and how many records carry it.

### Fixed

- Alert rules: the list no longer prints "status all; event severity all" on every event rule, and its short column
  headers stay on one line.
- A report with no sections printed an empty "Contents" heading; a report email with no key number printed a
  "Key metrics" heading over nothing.

## [6.5.0] - 2026-11-11

What the specification asked for and the 2026-11-10 audit found missing.

### Added

- Workbench: a period older than the kept traffic is read from the archive when the archive is on and reaches the
  period's start, with no request to the PCE. The page says the data came from the archive, which days were read
  and which days the archive has no file for. Lightweight mode, and an archive that does not reach the period, read
  the PCE as before. Alert detection does not read the archive.
- Reports: sections of the traffic, security risk, network inventory, app summary and audit reports that are an
  analysis segment carry an "Open in the workbench" link with the same filter, grouping and metric the section ran.
  Without a GUI external address no link is drawn and the report says why. Reports computed by their own analysis
  have no segment to link.
- Lateral movement: who initiates management-port connections — initiating users, initiating processes and system
  accounts, by distinct destination hosts — on the lateral movement page and in the lateral posture report, from one
  computation. Each says how many management-port flow records carry a user or a process, and where a ranking's
  read stopped. Lightweight mode says the rankings need kept traffic.
- Reports: readiness, ransomware, lateral posture, policy usage and custom reports with a traffic section list the
  managed hosts whose VEN reports blocked traffic only, or none, and say the numbers about them are incomplete.
- Alert rules: the rule list states each rule's condition and exclusion in a line of words and filters by type.

### Fixed

- Alerts: marking an alert known handles that alert too (it stayed in the unhandled count; only later alerts about
  the detection were grouped).

## [6.4.5] - 2026-11-11

Corrections from the 2026-11-10 audit of the code, the documents and the reports.

### Fixed

- Policy diff report: "last changed by" was a dash on every row. The PCE names a changed object under
  `resource_changes[].resource.<type>.href`; the report read a place the PCE never fills. It now reads the PCE's
  shape, a rule's event also counts for its ruleset, and a change with no event in the period says so.
- Audit report, failed sign-ins: the PCE records no user for a failed API request. The row says "not recorded by the
  PCE" (a user name the event does carry is shown) and gives the API called. An event type no user made (VEN
  tampering) says so in place of a dash. The findings name five users and count the rest.
- Policy resolver report: a rule that produced no row is named with the side that has no address (source,
  destination, both, or never in the same scope), in a finding and in the JSON file (`no_address_rules`).
- VEN status report: tampering events and unexplained ones are counted in the same unit; the report states findings
  (VENs not reporting, unexplained tampering, policy sync problems, Idle hosts that did not pass compatibility).
- Unmanaged endpoints report: findings ordered by severity, public sources first; 100.64.0.0/10 is "shared address
  space", no longer "private".
- Rule hit count report: rule names no longer carry the schedule marker. Lateral posture findings name hosts, not
  hrefs. Sync state, event status and tamper pattern read as words; a rule with no description is named by ruleset
  and rule id.
- zh_TW: Allowed/Blocked, Selective/Visibility Only and VEN are written as the PCE console writes them; four
  sentences that guessed a cause now state what was seen.
- `rollback.sh` no longer stops when the v6 unit is already gone. `install.sh --upgrade-from --port N` applies the
  port to the migrated settings, and says so when existing settings keep theirs.

### Changed

- Documents: the index and the REST reference describe v6 (the reference is generated from the API contracts); 5.x
  pages moved to `docs/legacy-5.x/`.
- Internal: services no longer import jobs and jobs no longer import web (checked by the layering gate).

## [6.4.4] - 2026-11-09

### Fixed

- VEN compatibility (VEN status report): read only for a VEN in Idle. The PCE writes the compatibility report while a
  VEN is in Idle; out of Idle the report it keeps is a leftover (lab: a visibility_only host still held one from
  2026-09-08), which 6.4.3 read and showed as current for every host not in Full. A host not in Idle now reads
  "not checked (not Idle)", and the oldest-report note counts only hosts in Idle.

## [6.4.3] - 2026-11-09

### Fixed

- VEN compatibility (VEN status report): read from the PCE's compatibility report of each VEN
  (`GET /vens/<id>/compatibility_report`: green, yellow, red). It was taken from workload `agent_health`, which carries
  no compatibility entries on a real PCE (lab 26.2.20: empty on every host), so every host read "unknown". The
  inventory reads the report once a day for each VEN not in Full, at most 200 per run; a host in Full reads "not
  checked". A warning or fail names the checks the PCE did not pass, and the report's data notes give the oldest
  report the PCE holds.

## [6.4.2] - 2026-11-08

Found by testing on .106 and .135 (rescue, uninstall and reinstall) and by sampling the lab PCE's /health every minute.

### Fixed

- PCE health alert: raised on two failed checks in a row (about 10 minutes), not on one. The lab PCE reports itself
  critical for under two minutes a few times a day (a required service, `database_monitor`, not running), and each
  check that landed in one was a HIGH alert.
- PCE health alert: says why: the check that failed, the status the PCE reported or the connection failure, the HTTP
  status of a server error, the PCE's own notifications, and how many checks in a row failed.
- `preflight.sh` no longer calls the settings and data `uninstall.sh` kept a partial installation; `install.sh`
  already installed over them.

## [6.4.1] - 2026-11-06

Found by the lab PCE write test of 6.4.0 (enforcement progression and traffic update rate, verified against the PCE's
own audit events).

### Fixed

- VEN fleet, VEN status report and enforcement preview: a VEN is online or lost as of the inventory read that copied
  its heartbeat. Aged against the clock, every host read close to an hour ago showed as lost (on .106: 19 hosts with
  heartbeats minutes old at the PCE, all listed as lost within 24 hours).
- Traffic update rate: the page no longer promises once a minute; the lab PCE 26.2.20 recorded every 30 seconds for
  600 seconds.
- The 5.x upgrade report no longer says v6 cannot progress VENs.
- `uninstall.sh --help` said a later install does not reuse the kept settings and data; it does.

## [6.4.0] - 2026-11-06

What 5.x had and 6.3.0 still lacked (parity audit 2026-11-06), and the features the v6 design had deferred.

### Added
- Alerts: an event catalog in the rule editor (categories, descriptions, which events take a status filter); flow
  conditions for either end, named PCE services, label groups, Windows service names, broadcast/multicast and an
  excluded process (the inventory now reads services and label groups); the reports filter offers the whole
  condition editor; a rule's cooldown is shown ("held until …") and can be reset; alert history can be kept forever
  (0 days); every enabled channel can be tested at once; "evaluate now" runs the collection and alert jobs at once.
  5.x rules using either-end, Windows service, transmission or excluded-process conditions now migrate.
- SIEM: per destination, lines sent and failed in the last hour, 24 hours and 7 days and the last hour's success
  rate; a DLQ line in full, the DLQ filtered and exported by error, purged by age and kept 30 days by default
  (`siem.dlq_retention_days`); turning certificate verification off needs a confirmation and is flagged.
- Reports: the VEN status report lists online VENs and their compatibility; network inventory lists endpoints seen
  with more than one label combination; findings carry MITRE ATT&CK techniques; the audit report correlates failed
  sign-ins with a following high-risk change; the traffic report has protocol distribution, top rates and bytes per
  connection and by app pair; new connections lists connections that stopped; reports can be deleted in bulk and
  opened in the browser (sandboxed); a saved workbench section reopens in Investigate.
- System: the product version is shown; the events timeout, the admin username, "run retention now", "clear the
  collected data" (typed confirmation) and backfill of events or traffic only are on the GUI; the same PCE at a new
  address keeps its data once the new address is verified to serve the same workloads; rule schedules can be edited
  and checked now; rule sets can be browsed; the upgrade report lists 5.x VEN progression records; the bundle
  carries THIRD_PARTY_NOTICES.
- VEN fleet: an overview of enforcement modes, versions, OS, online and policy sync states with a filterable host
  list; enforcement progression (forward only, preview with the connections that Full would block, explicit
  confirmation, per-host results and a log) and a temporary increase of the traffic update rate, both through the
  write key.

### Fixed
- A full SIEM DLQ no longer sends the same held record again on every run.
- The audit report reads the source address where the PCE puts it for API sign-in failures.

## [6.3.0] - 2026-11-06

### Added
- Reports read the archive back. Traffic and events older than the store keeps were written to `data/archive` but
  nothing read them; now a report whose period starts before the store's floor reads those days from their archive
  files (when the archive reaches that far; otherwise traffic is pulled from the PCE as before) and lists which days
  came from the archive, which were in neither, and any record it could not read. Audit reports read archived events.
- A manual report can name its own days ("Choose dates": first and last day, whole days in the display time zone);
  the date fields offer the range the data reaches, the archive's first day included. Schedules keep counting back
  from today. A period before anything readable is refused and says so.

### Fixed
- An audit report's event coverage no longer marks the days read from the archive as older than the data kept.

## [6.2.3] - 2026-11-06

### Added
- Every alert says what to do next, on its detail page (a "What to do next" card) and in the message: mail, Teams and
  the webhook payload (`next_steps`) for every alert, LINE and Telegram when the message is about one alert. The steps
  follow what fired — the PCE event type, the system check, the detector — so a custom rule about the same event gets
  them too. The PCE facts in them were checked against the vendor documents rather than copied from 5.x (a suspended
  VEN opens the host's firewall; the offline timer takes a host out of its peers' rules; unpairing leaves the firewall
  as chosen), and they name only pages and actions that exist.

### Fixed
- `reset-tls` and the installation guide named the certificate page "TLS"; it is System › Certificate.

## [6.2.2] - 2026-11-06

### Added
- System › Display sets the time zone (report schedules, report periods and alert times follow it); it could only be
  changed in the settings file. The page shows what `local` is on the server.
- Rescue commands `clear-allowed-ips` (an address list that shuts the operator out) and `reset-tls` (back to the
  self-signed certificate when a provided one stops the service); the installation guide lists every rescue command.
- `preflight.sh` in the bundle: says what `install.sh` would do in the prefix (fresh, upgrade of 5.x, upgrade of v6,
  older bundle refused) and checks the host and the bundle. `uninstall.sh`, copied into the installation: removes the
  service and the program, keeps config/, data/ and reports/ (`--purge` removes them too); `install.sh` in the same
  directory reinstalls with the kept settings and data. Both were in 5.x and in the v6 design, and missing.

## [6.2.1] - 2026-11-06

### Fixed
- An installed v6 can be upgraded with the offline bundle: `install.sh` over a prefix that holds v6 now replaces the
  program in place (settings, data, reports, logs and certificates stay) instead of refusing. It shows the plan first
  (`--report-only`, `--accept-report` as for 5.x), refuses an older bundle over a newer installation and settings or
  databases the new version would not start with, stops the service for the swap and starts it again if it was
  running. The replaced version, its settings and a copy of each database the new version migrates at its first start
  are kept in `previous/`; `restore-previous.sh` puts them back. Until now every v6 release could only be installed
  fresh.

## [6.2.0] - 2026-11-06

### Changed
- The console takes the 5.x look (Direction D) without changing a page, a menu or a word: warm white paper with
  hairlines and no shadows; Illumio orange only on actions, links and the current place (an orange rule beside the
  current menu item and under the current tab); page titles and numbers in Montserrat, bundled with the frontend
  (no request leaves the server; its OFL licence sits beside the font); severity and state colours from the 5.x set.
- KPI tiles read as one strip: an eyebrow with the tone's square, the number, the tone as a rule along the bottom.
- Section names in panels and cards are small spaced eyebrows; notices are a rule on the left instead of a box.
- The investigate page's 流量／事件 and 明細／排名 switches are segmented controls, not two filled buttons; basic mode
  and the on-demand report mark are neutral grey instead of the green used for "OK".
- Secondary text and links are a shade darker so they keep 4.5:1 on the warm hover and selected rows.

## [6.1.2] - 2026-11-05

### Fixed
- Policy resolver: rules whose sides resolve to no address (a label no host carries, a scope with no hosts) are
  counted — tile, opening sentence and the JSON/CSV `rules_no_address` — so "2 rules in force expanded into 0 rows;
  0 not expanded" no longer reads as a contradiction. They still add no rows.
- English opening sentences read "label: number", so a count of 1 is never "1 rules".
- Chinese reports count the PCE's connection counts added up in 「次」 (traffic, app summary, network inventory,
  readiness, policy usage; tiles and table columns 「連線次數」) and keep 「條」 for distinct connections (new
  connections), which had read as the same figure.
- A section's intro is the size of the paragraphs after it (the "how to read" sections showed two sizes).

## [6.1.1] - 2026-11-03

### Fixed
- Rule scheduling could not create a schedule on a real PCE (found in the lab acceptance on PCE 26.2): the dependency
  check before each provision lacked the `operation` the PCE requires (406), and the PCE's answer when other objects
  must go live too — a list of `{dependency, required_by}` — was read as an object, so a schedule needing them failed
  instead of being skipped.
- A schedule's own change that could not be provisioned is now discarded from the rule set's draft (the PCE's revert,
  limited to that rule set). Writing the old value back left the rule set marked as changed, so every later check and
  the next create took it for someone else's pending draft.

## [6.1.0] - 2026-11-03

### Added
- Five more anomaly detectors on allowed traffic (spec §6.5.8, second batch), each comparing a host or a pair of
  hosts with its own history:
  - **Reversed direction**: B starts connections to A where only A had ever started them (a database connecting to
    its application server).
  - **New port on a known pair**: two hosts that already talked start on a new port; medium when nothing had ever
    been served on that port at the destination (a new listener), low otherwise.
  - **Quiet host wakes**: a managed host silent for 7 days (settable 2–14) starts at least 100 connections in an hour.
  - **Data staging**: one internal host receives at least 1,024 MB in an hour from at least 5 internal hosts, three
    times its own most in any hour of the week before. Judged only on connections that carry byte counts, and says
    how many do.
  - **Off-hours activity** (low, home page only): a host with a daily routine active at hours it never was.
- Four best-practice rules for them. New installs notify; an upgraded install records them, and the operator turns
  each on from the rules page.

- A light security console (UI redesign, plan A): alerts are the home page — filtered by lateral movement,
  allowed-traffic anomaly, traffic, events and system, unprocessed first, with the alert's timeline, the facts its
  detection recorded that the vendor's tools cannot show, and quarantine offered only for a managed host in the
  inventory. Detection (attack surface with the previous day, every detector's state, paths, needs attention),
  Investigate (peer-precedent column), Hosts (search; usual destinations, processes and accounts over 30 days;
  what differs this week), Alert rules and notifications on one page with 7-day triggers and a rule test that
  writes and sends nothing, and System › Modes and data sources (both modes side by side, data status, disk use).
- **Rule scheduling** is back (UI redesign plan B, the 5.x semantics): enable or disable a provisioned rule, deny
  rule or rule set in a weekly window or at an expiry, checked every five minutes and provisioned with the optional
  write key. A target with any pending draft in its rule set is skipped; a provision that would take other
  unprovisioned objects live is not made and the schedule's own draft change is put back; an expiry is removed only
  once the disable is provisioned; the PCE's refusals are shown as it gave them. 5.x `config/rule_schedules.json`
  arrives as paused schedules on an upgrade.
- **Reports** open with one sentence computed from their own key numbers (in the mail subject too), then the key
  numbers and a findings-and-actions table; the light palette and print styles match the console. Reports and
  delivery shows templates in four columns, says what basic mode means for each, and lists each report's sentence.

### Changed
- Hourly activity is kept 15 days (was 8). An alert-rule file may hold 400 rules (was 360).
- Report settings and Rule Hit Count moved to Reports › Scheduled delivery (`/system/reports` redirects).
- Old addresses redirect: `/alerts` → `/`, `/lateral` → `/detect`, `/alerts/rules` → `/alert-rules`,
  `/system/channels` → `/alert-rules?tab=channels`. The home page summary API (`/api/home/summary`) is gone; the PCE
  probe result is on System › PCE connection.

## [6.0.0] - 2026-11-01

v6 is a rebuild of illumio-ops around detecting lateral movement, GUI only. See README.md and
docs/guide/v6-installation.md.

### Upgrading from 5.x
- `install.sh` upgrades a 5.x installation: settings, TLS, alert rules, channels, report schedules and SIEM
  destinations are carried over with a report of every key; SIEM audit forwarding and event alerts continue where
  the stopped 5.x got to (at least once); `rollback.sh` goes back. Data is not carried over: the PCE's retained
  history is backfilled for reports.

### Removed
- The 5.x code (`src/`, its tests, CLI, `deploy/`, its scripts and CI). Its documentation is kept in
  `docs/legacy-5.x/`.

## [5.x Unreleased]

### Removed

- **Enforcement progression is gone; this tool no longer changes a workload's
  enforcement mode.** The VEN page (now **VEN inventory**, 「VEN 盤點」) only
  shows where each VEN stands; move workloads forward in the PCE itself. The
  `/api/fleet/progress/{preview,apply,records}` routes, the batch-size setting
  on the PCE settings page and `config/fleet_progressions.json` records are no
  longer used. A `settings.fleet_max_batch` value left in `config.json` by an
  older version still loads and is ignored.

### Changed

- **The VEN inventory page was rebuilt.** It shows when its data was taken,
  six figures that each narrow the workload list (managed, online, heartbeat
  overdue, needs upgrade, unlabeled, VEN health), the enforcement
  distribution by mode and stage, what the health score is made of, the
  errors and warnings VENs report, label coverage per app/env, and the
  version spread. The workload list can be searched, filtered by stage,
  version, app or env, sorted on the server across pages, and exported to
  CSV. The page is read-only.

### Fixed

- **PCE health no longer stays red after a healthy manual check.** The web
  console cached `/api/status` for the whole browser session, so a probe that
  had failed once kept every PCE light red until a full reload, and "Check
  now" only repainted its own row. Live status snapshots now expire after 60
  seconds, and a manual check repaints the status card and drops the cached
  snapshot.
- **One dropped connection no longer raises a PCE health alert.** A probe that
  fails transiently (connection error, 5xx, 429) is tried once more before it
  is recorded; 401/403 and an unhealthy status the PCE itself reports are not
  retried.
- **A standalone `--monitor` daemon picks up config changes** (API key, URL,
  deployment type) made in the web console; it used to keep probing with the
  values it started with.
- **Pressing Enter on the login page signs in.**
- **Event alerts fire for new events only.** A cache backfill, a cursor reset
  or catching up after downtime used to page every matching historical event
  at once; immediate event rules now skip matches older than 24 hours (logged
  at INFO), so a backfill no longer pages old history while events from an
  overnight outage of this tool are still alerted. Count rules count a
  replayed event once.
- **One broken rule no longer stops the others.** An event rule that raised an
  exception ended the whole evaluation (and kept the cursor from moving); each
  rule is now evaluated on its own. A non-numeric `cooldown_minutes`,
  `threshold_window`, `port` or `pd` falls back or skips that rule with a
  warning instead of crashing, and the rule editor refuses non-numeric values.
- **PCE health rules honour `threshold_count`** (consecutive failures before
  paging) and send one `recovered` notice when a PCE that had paged is healthy
  again.
- **Failed logins are cooled down per source.** Events with no target (failed
  logins) are grouped by source IP for the per-target cooldown, so one noisy
  source no longer silences alerts for every other.
- **Traffic alert lag shifts both ends of the window**, so flows newer than
  the lag are left for the next cycle instead of being counted twice.

### Performance

Measured on a synthetic estate of 20k workloads and ~4,000 app|env keys.

- **XLSX export is linear in rows.** Every appended row was looked up by
  scanning the whole sheet; a 10k-flow report spent about eight minutes
  writing its spreadsheet and a 50k-row raw sheet most of an hour. 5,000 rows
  now take about a second.
- **Traffic report analysis at scale: 149 s → 19 s** for enforcement
  readiness, infrastructure scoring and lateral movement at 100k flows, with
  peak memory down from gigabytes to the size of the result. Output is
  unchanged, except that above 1,500 app|env path sources infrastructure
  betweenness is estimated from 500 evenly spaced sources.
- **An audit report over the cache read limit no longer fails.** Above
  `pce_cache.cache_read_max_rows` events it analyses the newest that many and
  says so on the report.
- **VEN inventory** keeps a per-workload list up to 100,000 workloads (was
  20,000) and parses its stored snapshot once per change instead of on every
  request.
- At most two web-console traffic reports generate at once; others wait.
  The cache's traffic ingest is no longer skipped when it waits behind a long
  aggregate or retention run, and the overview's blocked-traffic card reads
  a covering index.

### Security

- **Stored secrets no longer follow an address change.** Changing the PCE URL
  host, the SMTP host or a SIEM destination's host/port now needs the secret
  (API secret, SMTP password, HEC token) typed again in the same save;
  otherwise "test connection" sent the stored credential to the new address.
- **Report download/delete only touch report files**, and `report.output_dir`
  may not be (or sit in, or contain) `config/`, `logs/`, `data/`, `src/`,
  `deploy/` or `scripts/`. Pointing it at `config` used to serve
  `config.json` in full.
- **PCE writes take exact hrefs only.** Quarantine, lift, rule schedules and
  Rule Hit Count enablement refuse anything that is not a workload or
  ruleset/rule href; bulk requests are capped at 500 items and quarantine
  endpoints are limited to 30 requests a minute.
- **An audit log.** Every login attempt, quarantine, rule schedule change and
  Rule Hit Count change writes one JSON line to `logs/modules/audit.log`
  (who, from where, what, result). Module logs escape CR/LF so a request value
  cannot forge a log entry.
- **Rule Hit Count enablement will not provision someone else's draft.** If
  the firewall settings draft already holds unprovisioned changes it stops
  and says so instead of provisioning them along with its own.
- Webhook and Teams error messages no longer include the webhook URL; a
  password reset from the CLI rotates the session signing key; the systemd
  unit sets `UMask=0027` so new reports, cache and config backups are not
  world-readable.

### Known limitations

- Cooldown state and the event cursor are saved before alerts are sent. If
  the process is killed between the two, that cycle's alerts are lost.
- Delivery is all-or-nothing: when one channel succeeds, a failed channel in
  the same cycle is not retried.
- At 2–5 million flows a day the cache grows to 60–150 GB over seven days,
  traffic ingest takes about an hour of CPU a day, and the aggregate and
  retention jobs hold the cache's write lock for minutes. Reports over long
  windows at that volume analyse a disclosed sample (the read limit and the
  PCE's 200,000-flow query cap).
- Logging out clears the browser's session cookie but does not revoke a copy
  of it taken earlier; changing the password does.

## [5.2.0] — 2026-09-19

> **Upgrading — check any traffic rule that says Allowed or Potentially
> Blocked.** The interactive CLI's rule wizard has been storing those two the
> wrong way round since the tool's first release: choosing *Potentially
> Blocked* saved a rule that watched **allowed** traffic, and choosing
> *Allowed* saved one that watched **potentially blocked** traffic. The rule
> list showed the label you picked, so nothing looked wrong. Rules authored in
> the web UI were always correct — its form has carried the engine's
> numbering since the first commit that had one — and *Blocked* and *All*
> were correct everywhere. A stored rule carries no record of where it was
> authored, so there is no safe automatic repair: open each traffic rule whose decision is
> Allowed or Potentially Blocked and confirm it now names the traffic you
> meant. Re-saving it from either interface writes the corrected value.

### Added

- **A VEN fleet view, at Investigate → VEN fleet.** Where every managed
  workload stands on the way from `idle` to `full` enforcement, which VEN
  versions are out there, what the PCE's compatibility check says about the
  ones still in `idle`, and which workloads carry no `app` or `env` label and
  so cannot be named by a policy. The page reads the snapshot the VEN summary
  job already writes — it never queries the PCE itself, and it renders no
  numbers at all before that job has run once: "not analysed yet" and "nothing
  out there" look identical as a zero and mean opposite things on a call.

  The fleet health score is one number over five parts (online, enforcement
  progress, version consistency, heartbeat freshness, compatibility). A part
  with no data is dropped and the remaining weights renormalised rather than
  counted as zero, and the page says which parts were left out — otherwise
  simply not having set a target VEN version would make a healthy fleet look
  broken.

- **Two-phase enforcement progression.** Preview shows exactly which workloads
  would change, which are offline (they change too, applying at the VEN's next
  heartbeat — left unticked so the choice is yours), and which are left out
  with the reason. Apply writes one field, `enforcement_mode`, forward only:
  `idle` → anything, `visibility_only` → `selective`/`full`, `selective` →
  `full`. Never backwards.

  If any workload in the batch is ineligible the whole batch is refused and
  nothing is sent — a partial apply leaves nobody knowing which hosts moved.
  Each run is recorded to `config/fleet_progressions.json` with every
  workload's previous mode, so a progression can be reversed by hand. The
  success message says the change was *sent*: the PCE has it, and each VEN
  applies it when it next reports in.

- **Four fleet chapters in the VEN status report** — enforcement pipeline,
  compatibility checks, fleet health score and label coverage — plus a `Fleet`
  sheet in the workbook carrying every workload, uncapped. The report and the
  web console call the same analysis function, so they cannot disagree about
  how many workloads sit in a stage.

- **`ILLUMIO_OPS_STATE_FILE` redirects `logs/state.json`**, the way
  `ILLUMIO_OPS_ANALYSIS_LOCK` already redirects the analysis lock, and every
  reader of that path now goes through one resolver instead of joining it
  again locally. Only the test suite sets it. The file it points at is the
  live state of whatever service a checkout is running: `dispatch_history` is
  capped at 50 rows, so writes there evict real delivery records, and the
  watchdog's failure counter and cooldown live in the same file, which decides
  whether a real deployment's next outage alert fires at all.

- **Every alert digest now says which box sent it.** LINE, plain-text and HTML
  mail and Telegram carry a `Source` line: this host, the PCE netloc it watches
  and the org id. Several instances can share one LINE destination, and until
  now nothing in the message could tell them apart — an alert arrived on
  2026-09-12 and an hour went into ruling out four other hosts before the
  question was even answerable. Credentials never enter the label, and every
  lookup degrades to a shorter string rather than raising: an alert that cannot
  be addressed still beats an alert that never goes out. Teams cards and the
  webhook payload are unchanged.

- **A finished PCE outage is kept instead of erased.** `pce_stats.last_incident`
  records the run that just ended — when it started and ended, how many failures
  it counted, the error that opened it and the one that closed it, and whether
  anyone was alerted. The watchdog also writes a `watchdog` entry on the event
  timeline when it fires. Logs rotate and counters reset; that entry persists in
  the state file and merges by append.

- **The workload table sorts, and one button accelerates the whole result.**
  Columns opt in through the shared table component, whose header is a button
  rather than a clickable `th` — the resize grip shares that cell, so a th-level
  handler would sort on every column drag, and a button is reachable by
  keyboard. The component reports the sort and the *area* performs it, because
  the table only ever receives the current page: sorting there would order fifty
  rows while the operator believed they were seeing the top of the list. Sort
  keys follow what the cell renders (the status column sorts by online-ness then
  name), and missing values sort last in both directions. "Accelerate all"
  targets every row in the current result rather than the current page — paging
  is a display concern and must not change what an action acts on — and the
  existing drawer still states the total, the managed count and the skipped
  count before anything is sent.

- **Agent tampering events carry what they always carried.** PCE 26.2 puts the
  triage facts in `notifications[].info`: whether the VEN reverted the change,
  the classification, the window, the count, and in `info.events[]` the process
  that did it with its tamper type. The normalizer read one field out of that
  bag and dropped the rest, so no screen could say whether a tampering had
  already been reverted. It now takes every scalar wholesale — a whitelist would
  break again, silently, at the next PCE release — and the alert page labels the
  fields it knows and lists the ones it does not. The audit report's mod04 gains
  an agent-security table that does not wait for a follow-up policy change to
  have something to say, and separates reverted from unreverted tampering. An
  older PCE that says nothing renders a dash, never "not reverted".

- **A standing check on event parsing** (`tools/audit_event_fields.py`,
  `src/events/field_coverage.py`). Nothing was watching the gap between what the
  PCE sends and what we read, which is why the tampering fields could go missing
  for a release with every test green. Events are flattened to leaf paths and
  subtracted from a ledger where each path is either read or carries a written
  reason for being ignored; the tool runs it against a live PCE (run it after a
  PCE upgrade) and a CI gate runs it against a paths-only corpus of 29 real
  event types. It found `info.events[].process_name` on its first run.

### Changed

- **Three settings now live on the PCE settings page**, under the API
  connection: `fleet_target_ven_version` (the VEN version this fleet should be
  on — leave it empty and no version comparison is made, and the fleet health
  score simply does not count that part), and `fleet_max_batch` (how many
  workloads one progression may change at once; the PCE's own ceiling is
  1000). `fleet_index_cap` is settable too but has no control: past that many
  workloads the per-host list is dropped from the stored snapshot and the page
  says so, while the counts stay exact.


### Fixed

- **A narrow table no longer sits in an oversized bordered card.** Every
  report's table panel is supposed to shrink to the table it holds, so that a
  four-row summary looks like a small table rather than like a rendering
  fault. The column-fitting script relies on it — when every column is narrow
  or numeric it deliberately leaves the spare width unspent — but the
  declaration that made the panel shrink was lost when the report shell was
  rebuilt, while the two comments describing it were kept. Any table of short
  values has rendered inside a full-width empty box since. Wide tables are
  unaffected and keep their horizontal scroll, and "no data" panels stay
  full-width cards.

- **The VEN report's fleet chapters no longer print internal field names.**
  The enforcement pipeline showed its stages as `idle_compat_unknown` and
  `visibility_not_ready` — the analysis code's own dictionary keys, which are
  not the PCE's vocabulary and in two cases not anyone's. They now read the
  way the same buckets read on the VEN fleet page, in both languages, and the
  two surfaces are held to the same words by a test. The fleet health score's
  Counted / Not counted column gained the header it never had; the label
  coverage tables stopped repeating their own heading as a column header and
  now say that their second column is a breakdown by enforcement mode. The
  pipeline chapter's how-to-read no longer promises sample lists it does not
  print — that sentence belongs to label coverage, which does cap its lists
  at 50 and say so.

- **An `api.url` carrying `user:password@` no longer shows the password to
  anyone.** `normalize_pce_url` keeps userinfo deliberately — it is part of the
  credential the API authenticates with — but five places then rendered that
  authority for a human to read: the source line in each alert digest, the
  console URL, the CTA base behind the "view dashboard" link in alert email,
  the `api_url` the GUI status endpoint puts in the page chrome, and two CLI
  status lines. Every one of them now carries host and port only.

  `config show` was the sharpest of them: its own docstring promises it "never
  prints credentials in plaintext", but it masks by field *name*
  (`key`/`secret`/`password`/`token`), so a password living inside the *value*
  of `api.url` printed in full beside a dutifully redacted `api.key`. It now
  shows `https://[REDACTED]@host:port` — a dump should still say that the URL
  carries a credential, or an operator cannot explain their own auth
  behaviour. The two display-only surfaces drop the userinfo entirely.

- **A successful probe no longer erases the evidence of the outage it just
  ended.** `record_pce_success` zeroed the failure counter *and* cleared the
  watchdog's cooldown timestamp, so a watchdog alert reporting 936 consecutive
  failures was followed two minutes later by a state file saying `0` / `None` —
  the self-healing path ate the post-incident diagnosis. Zeroing now applies to
  the live counter only.

- **The watchdog message says how long the blind spot has lasted.** It used to
  report a cycle count, which means nothing without the poll interval, and it
  quoted `last_error` — merely the most recent error, which can belong to a
  different stage than the failures being counted (the same alert cited a
  `/noop` 401 while `last_error` was `/health` returning `critical`). It now
  opens with elapsed time, keeps the count as a parenthetical, and quotes the
  error that *opened* the run. A run already under way across the upgrade has
  no recorded start; it says so ("duration unknown") rather than inventing a
  duration or silently dropping the figure.

  The message also states that no alerts during the blind spot is not the same
  as no events. It appears beside "security events: 0" in the same digest, and
  that zero is *caused by* the blindness — the reading most likely to be taken
  from it is the opposite of what it means. A gap shorter than a minute reads
  "less than 1 min", because "failing for 0 minutes" contradicts itself.

  > **Upgrading — the watchdog alert's wording has changed.** Anything
  > downstream that matches on the text of a health alert's `details` (the
  > webhook payload ships the bucket whole) needs rechecking. `pce_stats` also
  > gains `failure_run_started_at`, `failure_run_first_error`,
  > `failure_run_first_stage` and `last_incident`; existing state files pick up
  > the defaults on the next write.

- **The home page no longer reprints the alert list.** The alerts area is one
  click away and owns the same rows with filtering, paging and detail. The
  headline still says how many are open and the instrument strip how many fired
  in 24 hours; when `/api/alerts` is down the headline shows a dash rather than
  a confident zero, which would have said there was nothing to do.

- **The app-summary drawer's environment picker stopped offering app names.**
  Both selects were filled from one unkeyed label list, so choosing an
  environment meant finding it among values that could never be one. Each now
  comes from its own keyed query through the object-filter system, with the
  key filter applied at the endpoint so the truncation note counts what the
  select actually shows.

- **The bandwidth tables dropped their "Rate Basis" column.** This PCE reports
  no per-interval duration, so every rate is a lower bound and the column
  printed the same value on every row. The basis is now a sentence at the top of
  the section, which still distinguishes an all-bound population from a mixed
  one.

- **The CLI rule wizard wrote the wrong policy decision for two of its four
  choices.** `pd` is the PCE ordinal — `0` allowed, `1` potentially blocked,
  `2` blocked — and that is what the rule engine, the web UI's rule drawer and
  the dashboard queries all use. The CLI wizard mapped menu item 2 to `0` and
  item 3 to `1`, and the CLI's rule list mislabelled those same values to
  match, so the lie was consistent from end to end and invisible from inside
  the CLI. (A July fix aligned the list *to the wizard* rather than to the
  engine, entrenching it.) The ordinal now has one named home,
  `analyzer.PD_DECISION`, and the wizard's menu, its edit-time preselection
  and the rule list all derive from a single table. The new gate asserts
  purpose rather than the table: a rule authored by choosing menu item N must
  match traffic whose `policy_decision` is the one that item names, and no
  other.

- **The rule simulation blamed the time window for exclusions it had not
  made.** The summary line printed the count that survived *every* filter
  under the heading "time filter", so a rule that matched nothing because of
  its policy decision sent the operator off to widen `threshold_window` —
  which could never help. The line is now labelled for what it counts, and
  when nothing survives, the simulation breaks the loss down by stage (window,
  then policy decision, then the rest) and lists the policy decisions actually
  present in the traffic. On the test appliance that turns a dead end into the
  answer in one line: of 23,161 flows, 320 fell inside the rule's 10-minute
  window, 0 of those carried the decision it filters on, and the traffic
  present is 16,818 unknown, 6,242 potentially blocked and 101 allowed — not
  one blocked flow for the blocked-only rule to find, which is why it never
  fired and why widening the window could never have helped.

## [5.1.0] — 2026-09-07

> **Upgrading from 5.0.0 — one thing changes under your fingers.** The
> interactive CLI's main menu went from six areas to five: Alerting and
> Automation merged into Policy. Anything that drove the menu by keystroke
> order needs adjusting — inside Policy, the two scheduler entries that used to
> be Automation's 1 and 2 are now 10 and 11, and everything else kept its
> number. The `illumio-ops` click sub-commands and their arguments are
> unchanged, so scripted use is unaffected.

### Added

- **The home page leads with four instruments again** (`HM-06`): VEN health,
  flagged flows over the last seven days, the ingest pipeline, and alerts
  fired in the last 24 hours. Every figure comes from
  `/api/dashboard/overview`, which the home page already loaded for its health
  lights — four of its ten branches simply had no reader — so this adds no
  request and no backend change. Each cell links to the page that explains it
  (PCE, traffic search, cache, alerts); when the cache is off or a panel
  cannot be computed the cell shows a dash and the reason rather than a zero.

- Dispatched alerts are now persisted to `logs/alerts.sqlite` (owner-only,
  WAL) with the dispatch outcome per channel; a DLQ replay updates the same
  record instead of adding one. New `GET /api/alerts`, `GET /api/alerts/<id>`,
  `PATCH /api/alerts/<id>` (new / ack / done) and
  `GET /api/alerts/<id>/traffic_query`, which rebuilds the flow query from the
  alert's rule. Retention follows `archive_retention_days` through a new
  daily `alerts_retention` job (0 = keep). Alert items also carry `rule_id`
  and `rule_type`, which appear as additional fields in webhook payloads.
- `POST /api/policy/explain` asks the PCE Rule Search API which allow / deny /
  override-deny rules cover a flow, resolving each end from its workload href
  or from an IP (managed workload, then ip_list range); `consumers` is the
  source side, as measured on PCE 25.2. PCE errors are returned as `502`
  with the PCE body, never hidden.

- **The report shell moved to the v3 palette**, and its design authority moved
  with it to `design/v3/reports/shell.css`. Accent, page grounds and hairlines
  now take the GUI's values; body ink stays print black, because reports get
  printed. `design/v2/reports/shell.css` stays where it is as the historical
  baseline — the reviewed PDFs were produced from it.

- **Chart colours come from the shell's tone tokens** rather than four
  hand-written tables. `report_shell` parses its own `:root` block, so a
  palette move reaches matplotlib too. Charts and table badges now agree on
  what a severity looks like; before this a LOW finding was green in a pie and
  info blue in the badge beside it.

- SIEM destinations can subscribe to a subset of traffic policy decisions
  (`traffic_pd`: `allowed` / `potentially_blocked` / `blocked` / `unknown`;
  empty = all). The filter is applied where a row enters the dispatch queue —
  the ingestor's inline enqueue and the safety-net backfill agree — so a
  blocked-only destination never has an allowed flow queued for it. Exposed in
  the GUI destination form (shown when traffic is forwarded), the CLI SIEM
  menu, and the REST destination API. Rows already queued before a change are
  still delivered.

### Changed

- **The interactive CLI has five areas, the same five as the GUI.** Alerting
  and Automation became Policy; Overview became Home. Item numbers inside
  Policy are unchanged except Automation's two, which are now 10 and 11. The
  wizards' breadcrumbs follow (25 sites), so none of them names an area that no
  longer exists.

- **The GUI tour describes the five areas.** It had been sending operators to
  `#/overview`, `#/alerting/*`, `#/automation/*` and `#/investigate/inbox`.
  A new gate parses the route list out of `shell.mjs` and fails when the guide
  names a route the app does not have, or leaves an area undocumented.

- **The settings page type lands** (§5.1's third). Notification channels is a
  left list of the five channels — state, and what each still needs — beside
  one open form; it replaced five forms side by side under a status card that
  repeated the same five states. Cache, PCE connection, Security and Interface
  & Reports now read as named groups: an h4 and one line saying what the group
  is for, beside its fields. SIEM and TLS keep flat forms — three and four
  controls under a panel title that already names them.

- **Traffic search gave back a third of its width**: the permanent filter-
  syntax rail is a "?" in the page head.

- **The code face is for identifiers.** A deployment type reached the operator
  as `On-premises`, an interval as `87m`, a job as `never ran`, a link as
  `Go to PCE Connection`, and a failed PCE as a display-size, four-line
  `PCE credentials were rejected (authentication failed).` — all in the
  monospace face. Figures now take Montserrat tabular and prose takes the
  interface face.

- **Copy stopped explaining this app to its operator.** Forty-seven read-only
  rows carried the key they are stored under; nine of them stated a constant
  and were deleted rather than renamed. Seventeen more sentences named an
  internal field, one shipped a bug report as UI copy, and one pointed at a
  page v3 had already deleted.

- **A page's title now names the page, not the area it sits in.** Every area
  helper passed its own `gui_nav_<area>` key, so all four Investigate pages
  were headed "Investigate" and all ten System pages "System" — under a
  breadcrumb that already ended on the real page name. 19 pages in all. The
  title is derived from the same `NAV` table the navigation and the
  breadcrumbs read, so the three cannot drift apart.

- **The left-hand navigation reads Traditional Chinese**: `Policy` → 規則 and
  `Rulesets` → 規則集. Both terms stay English in reports, the CLI and page
  bodies — this is a per-key exemption in `src/i18n/data/glossary.json`
  (`exempt_keys`), honoured by both the glossary test and the i18n audit, not
  a removal from the preserve list.

- **Copy that explained this app's own wiring is gone**, with the 28 keys
  behind it: the panel titled "Stored, with no control in this form" and its
  per-row captions, the DLQ drawer's list of the fields a record would have,
  the note pointing at a request-body pane that no longer ships, "this is the
  only control for this setting", and the module-log caveat about two names
  lacking an `i18n_key`. Nothing is dropped by removing the first — saving
  starts from the whole cached settings object, so uncontrolled keys travel
  unchanged whether or not anything renders them.

- `gui_siem_dispatch_tick` and `gui_siem_dlq_max` had config keys as their
  English values (`dispatch_tick_seconds`, `dlq_max_per_dest`) while zh_TW had
  real labels, so the English GUI captioned two form fields with their storage
  keys.

### Fixed

- **The security-risk report could not be built at all** whenever a workload
  reported a non-idle enforcement mode. The enforcement-mode legend spelled a
  dictionary fallback `{{}}` inside an f-string, which is a set containing an
  empty dict, so the render raised `TypeError` and `_mod13_html` has no
  caller-side guard. Latent since April; this lab's distribution had always
  been empty, so no report ever hit it.

- **The Home screen printed its own template** — `語言: {lang} | 佈景: {theme}`.
  `t()` takes `lang` as its language selector, so a caller's `lang=` never
  reaches `format()`, and `t()` answers the resulting `KeyError` with the raw
  template and one warning line. A new check derives the reserved names from
  `t()`'s signature, so a future parameter is covered the day it is added.

- **An event alert was drawn as if it were traffic.** `payload.raw_data` holds
  flows for traffic and bandwidth alerts but raw PCE events for event alerts,
  and the alert page mapped whichever it found through the flow renderer: a
  headline about connections that were not connections, two rows of dashes, and
  a figure row calling events "connections" beside "0 pairs" and "0 covered by
  a rule". The page now reads flows only from the alerts that carry them.

- **A failed schedule shows on the home page again**: the v3.1 rewrite of the
  schedule card dropped the mark 3B carried, so a schedule whose last run
  errored read exactly like a healthy one.

- **The home page stopped pulling every ruleset to read one number.** The call
  already passed `{page: 1, size: 1}` and the endpoint has always honoured
  both, but the GET map entry was a fixed path string, so the parameters never
  reached the wire.

- **#/reports' filename column existed at twenty pixels.** Five fixed columns
  asked for 634px inside a 654px table, so every name rendered as two
  characters and an ellipsis.

- **Twenty-two labels were cut short at the default width** — `.kpi` was a
  fixed four columns in a 320px aside, and the labels were nowrap + ellipsis.

- **The event detail pane no longer widens the whole page.** `.kv-list` was a
  bare `display: grid`, so its implicit track was `auto` — minimum
  min-content — and a value is `white-space: nowrap`, so one event href sized
  the track to 399px inside a 340px aside and pushed the document to 1320px at
  a 1280px viewport, giving every page a horizontal scrollbar. The track is
  now `minmax(0, 1fr)`; `min-width: 0` on the value was already present and
  cannot fix this, since it lets a flex item shrink without lowering the row's
  min-content contribution.

- **Web GUI v3.1 — the workbench.** The top bar becomes a left-hand
  navigation that owns the five areas and the current area's sub-items, with
  the open-alert count on Investigate; the command-palette entry and the user
  popover move to its foot. Every page gets one head — breadcrumbs, a sentence
  title, at most one primary action — built by a single component the areas
  delegate to.

  Home leads with the ten most recent alerts, one row each, and keeps three
  quiet cards beside them: the six system lights (each with its reasons a
  click away), today's schedule, and where policy stands. The five-light
  instrument rail, the 7-day traffic-decision band and the posture drawer are
  gone; the lights' computation is unchanged.

  The alert inbox and the five-step investigation flow are removed. In their
  place, `#/investigate/alerts` lists the alerts and `?id=` opens one: what
  happened, who was talking to whom — with each flow's covering rule fetched
  from the PCE as the page loads — what you can do, and the dispatch record
  folded away. `#/investigate/inbox` redirects, keeping its query.

  Copy: no control's text is a route any more (six modules were gluing the
  "go to" word onto a route variable, and so was the command palette); no
  settings field is labelled with its storage key; no heading is set in
  capitals; a credential shows a chip saying whether it is set. Two lints and
  three DOM gates hold each of those, and the counts they permit are recorded
  per file so they can only fall.

- **Web GUI v3 — five task-oriented areas.** The six v2 areas become Home,
  Investigate, Policy, Reports and System; Automation is dissolved (rule
  scheduling under Policy, report schedules under Reports, background jobs
  under System). Old hashes (`#/overview`, `#/alerting/*`, `#/automation/*`)
  redirect to their new page with the query kept, so bookmarks and the
  mail / LINE deep links keep working.
- `#/home` replaces the overview board with five cards that answer five
  questions — open alerts, health, today's schedules, seven-day policy
  changes, posture. The Top-10 rankings and saved queries move to the
  traffic page, the audit / snapshot / policy-usage summaries to Reports,
  and the system detail cards to their System pages. The health rail now
  lives on the home page only.
- **Investigate hub.** The Investigate area opens on an alert inbox
  (status / type filters, new → in progress → done) with an alert detail
  page. "See traffic" opens the traffic page scoped to that alert: the
  query is rebuilt from the alert's rule and run, a context strip shows
  which alert you are chasing, and every traffic row has a Rules button
  that asks the PCE which allow / deny rules cover the flow and offers the
  next action — isolate, schedule a rule change, mark the alert done.
- **Light-first brand workbench look.** White surfaces, hairline borders,
  Illumio orange reserved for actions (filled controls use the deeper
  AA-safe shade), Montserrat for display type and numerals; the dark theme
  stays as the alternate. Buttons and rows are a little roomier.

### Removed

- **The shadow-compare panel** on the event viewer: it ran the current event
  matcher and the legacy one over the same events and listed the rules whose
  results differ — a tool for whoever was migrating the matcher, on a page an
  operator opens to read audit events. `GET /api/events/shadow_compare` is
  untouched; `src/events/shadow.py` also serves `/api/events/rule_test`.

- **The "Stored, with no control in this form" panel** and its per-row
  captions, the DLQ drawer's list of the fields a record would have, and the
  module-log note about two names lacking an `i18n_key` — 28 keys in all.

## [5.0.0] — 2026-09-02

### Added

- A report produced by **`illumio-ops report draft-policy`** now says so on its
  cover. It and `report security` wrote files nothing could tell apart — the
  same filename prefix, the same cover title, the same report type in the
  metadata sidecar — so two files side by side gave no clue which command made
  which. The filename and sidecar type are unchanged; only the cover now
  distinguishes them.

- Traffic search on the Traffic & Workloads tab now offers three honest
  data sources instead of two mislabeled ones: cache-first (the default —
  reads the local cache and only queries the PCE for whatever the cache
  doesn't cover), a direct PCE query that never touches the cache, and
  archive, which streams the daily archive files for an operator-picked
  date range straight off disk. Every response now says which source
  actually answered — a plain cache read, a live PCE query, a merge of
  the two, or the archive — so a result stitched from cache plus a
  gap-filling PCE query no longer looks identical to a pure cache read,
  and it flags when a result list was capped or an archive summary is a
  bounded top-N rather than a complete count. The archive path can't
  evaluate every condition a live query can (label groups, actor groups
  and the free-text search among them, since those only ever ran against
  the live cache); asking it to try now fails with a plain list of which
  conditions it can't check, instead of silently ignoring them.

- **`illumio-ops cache flush --confirm`** — a new CLI command to clear the
  cached PCE data and the state derived from it (events, traffic records,
  ingestion watermarks, alert cooldowns, SIEM queue) without re-pointing the
  appliance. When an appliance ever connected to multiple PCEs, switching
  between them never cleared the cache, leaving it a mix of data from both
  environments with nothing marking which came from which. For appliances
  staying on their current PCE (which is most of them), this command is now
  the way to clean up: `config login --pce-target-change flush` clears only
  when the PCE also changes, so it doesn't apply here. At upgrade time, if the
  appliance's config carries two or more distinct PCE targets in `pce_profiles`,
  the installer prints a warning and offers both remediation paths: keep
  the current PCE and run `cache flush`, or switch to a different one using
  `config login --pce-target-change flush`. The warning also reminds you that
  archived day files may span both PCEs and should be moved (not deleted) aside
  if you want to start fresh on the new one.


- PCE health monitoring now probes the official SLB endpoint
  `GET /api/v2/node_available` after a passing `/health` (healthy = HTTP
  200/202; 404/502/no-response raises the existing pce_health alert). Data
  integrity telemetry: unrecovered collection-GET truncations persist to
  `logs/data_integrity.json` and surface as a warn table on the
  Integrations overview; `raise_on_error=True` collection getters now raise
  `TruncatedCollectionError` instead of silently returning a truncated
  page. A new cross-layer filter-key chain invariant test locks all seven
  whitelist layers against silent-drop regressions.


- Job health observability: every scheduled job records its last run and
  status to `logs/job_health.json`; the Integrations overview shows a Job
  Health table (never-ran and overdue jobs flagged) plus a TLS certificate
  card, and a daily job renews the self-signed cert on disk when close to
  expiry (restart still required to apply). Rule schedules now persist and
  display per-schedule last-run state like report schedules; VEN/posture
  dashboard tiles show data freshness and grey out when stale; alert channel
  settings cards gained a test-send button.
- VEN report: policy sync tracking for VENs that report normally — a KPI, a
  dedicated section, and an XLSX sheet flag online VENs with agent health
  errors/warnings, a sync state stuck off `applied`, stale firewall config, or
  policy received but not applied (vendor-verified signals; the deprecated
  `security_policy_refresh_at` column was replaced by
  `security_policy_received_at` with a fallback for old PCEs).


- New filter keys, wired end-to-end across the full seven-layer chain (PCE-native
  query payload where the PCE API supports it, the async-query client-side
  matcher, and the cache/report DataFrame matcher): `process_name` /
  `ex_process_name`, `windows_service_name` / `ex_windows_service_name`, and a new
  `transmission` include key (`transmission` / `ex_transmission`;
  `transmission_excludes` remains a supported alias for the exclude side). All
  three match case-insensitively on the full string, accept a scalar or a list of
  values, and are null-tolerant: a flow row missing the underlying field fails
  closed for an include filter and is never excluded by an exclude filter.

- Fail-fast SQLite runtime check: entry points now refuse to start with a clear error
  when the linked SQLite is older than `3.35.0` (`src/runtime_checks.py`), instead of
  failing later with cryptic ALTER TABLE / window-function errors.
- `/usr/local/bin/illumio-ops` CLI wrapper installed by `install.sh` so the CLI is on
  `PATH` without manually activating the bundled venv.
- `preflight.sh` now checks the bundled SQLite version against the `3.35.0` floor and
  reports the existing cache DB's `user_version` before install/upgrade.
- Schema registry hardening: a frozen-baseline drift guard test now fails if a future
  column-migration entry silently rewrites `_ADDED_COLUMNS` history, and opening a
  cache DB with a newer `user_version` than the running code knows now emits a
  downgrade warning instead of proceeding silently.
- `install.sh` gained a downgrade guard (blocks installing an older bundle version
  unless `--allow-downgrade` is passed), a running-service guard (stops the service
  before overwriting files and prompts to restart it after), and post-install
  verification (`verify_deps` + a smoke check) that fails the install if the new
  environment is broken.
- Enforcement Readiness Report (`report readiness`, CLI + GUI + scheduler): a
  standalone report answering "which app (env) can safely move to enforcement
  next" — readiness score/grade, an advancement queue ranked ready-first with
  per-app blocking factor and recommended action, factor breakdown, remediation
  recommendations, and a trend chapter. Shares its scoring engine with the
  Security report's Enforcement Readiness chapter (same `enforcement_readiness`
  analysis, so the two reports never disagree on a given app's score). Available
  in HTML/CSV, in both English and Traditional Chinese.
- Plain Traffic Flow Report profile (`traffic`): overview, policy decision summary,
  app/env distribution, bandwidth, unmanaged overview. Runs only lightweight modules.
- Trend/drift credibility hardening (phase 6): the Baseline Drift chapter now excludes
  noise signatures (ICMP, port 0, ephemeral ports ≥49152) from both the new/disappeared
  tables and their counts, and collapses `(unlabeled)→(unlabeled)` pairs into a single
  summary line instead of listing them as individual pairs. Both the Baseline Drift
  chapter and the per-report Trend section now carry snapshot metadata (window/
  data_source/profile); when a run's window differs materially from the previous
  baseline/snapshot, drift comparison is refused (a note explains why, and a fresh
  baseline is still saved) and the Trend section shows a caveat naming the differing
  fields — snapshots saved before this metadata existed compare exactly as before (no
  refusal, no caveat). Also fixed an off-by-one in the trend snapshot lookup that made
  the Trend delta always compare against the run before the previous one instead of
  the previous run itself; it now appears from the very next report after a baseline
  exists. This closes out the 2026-07-02 traffic/security report-split spec — all six
  phases (report split, security/inventory simplification, XLSX unification, audit/
  policy-usage/VEN slimming, and this trend/drift hardening) have now shipped.

### Changed

- Changing `api.url` or `api.org_id` now asks first, wherever you change it:
  clear the PCE-derived cache, ingestion watermarks, alert cooldowns and SIEM
  queue, or declare it the same PCE reachable at a new address and keep them.
  Rotating the key or secret alone still saves without asking. The GUI's system
  settings page and the interactive `illumio-ops` settings menu both prompt;
  `illumio-ops config login --no-interactive` refuses the change outright
  unless `--pce-target-change flush` or `--pce-target-change same-pce` says
  which, so an automated run cannot re-point the appliance by accident. Editing
  `config.json` by hand is still unguarded — nothing watches that file — and
  leaves the old PCE's cache and watermarks in place.
- **GUI redesign v2, phase 2A — the web interface is rebuilt.** The eight-tab
  layout is replaced by six areas (overview, investigate, alerting, automation,
  reports, system) reached through a hash router, with 18 routes in total. The
  frontend is now ES modules under `src/static/js/v2/` with no build step, a
  design-token stylesheet, a command palette, and a light/dark theme that
  applies immediately instead of on the next page load. Every legacy page
  script (`dashboard.js`, `settings.js`, `integrations.js`, `rule-scheduler.js`,
  `actions.js`, `alerts.js`) and the old `index.html` are deleted.
  This is the release that ships it: `src/__init__.py` reads 5.0.0 and the
  user guide describes the six areas.
- Coverage of the redesign is enforced by `tools/gate_coverage_live.py`, which
  drives a running instance (local or a deployed appliance, with `--base-url`)
  and requires all 102 `data-cov` anchors to be present.
- `PUT /api/report-schedules/<id>` now requires a valid `report_type` in the
  request body, the same as `POST` always did. The storage layer merges a PUT
  body into the stored schedule field by field, so a partial update was
  possible before: a third-party script sending only `{"hour": 9}` used to get
  a 200 and now gets a 400. The shipped UI always sends the whole schedule
  body, so it is unaffected — this only reaches hand-written API callers.
- Report schedules of type `app_summary` are now rejected without a non-empty
  `app`, on both `POST` and `PUT`. Such a schedule could never produce a
  report: every tick raised `app_summary schedule requires an 'app' value` and
  logged an error. The interactive CLI wizard already refused to create one;
  the API did not.
- The interactive CLI's report-schedule wizard now lists every valid report
  type, numbered from a sorted list, instead of the three it used to offer.
  The numbers therefore moved: option 1 is `app_summary` and option 3 is
  `network_inventory`, where they used to be `traffic` and `ven_status`.
  Editing an existing schedule prefills its current type, so pressing Enter
  keeps what is already stored; typing a remembered number does not.


- Traffic queries and reports that do not explicitly pick policy decisions now
  include `unknown` (the vendor domain is blocked / potentially_blocked /
  allowed / unknown; `unknown` covers idle/snapshot-mode VENs and
  Flowlink-unmanaged flows). Traffic report totals may rise versus earlier
  runs because unknown flows are now counted. Traffic data cached/backfilled
  before this version was fetched without unknown flows — re-run the cache
  backfill if cache-sourced reports should include them.
- Report cards, generation modals, and the app header now use
  content-specific icons instead of a shared shield (shield stays with
  Security & Risk); the header carries an original micro-segmentation mark.
- The `pdf` report format was removed from the CLI (`--format` now offers
  html/csv/xlsx/all): no exporter ever implemented it, so selecting it
  silently produced no file with exit code 0. The removal guard tests that
  were supposed to enforce this only matched an unrelated argparse choices
  list and have been strengthened to scan every choices list plus
  `_REPORT_FORMATS`.
- The SIEM forwarder no longer logs a startup "PREVIEW" warning
  (`src/siem/preview.py` removed) — the feature has been GA per the earlier
  changelog entry and the warning contradicted it.
- The Windows NSSM service now registers with `--monitor-gui --interval 10`,
  matching the Linux systemd unit (previously `--monitor`, which silently
  omitted the Web GUI on Windows service deployments). Already-registered
  services keep their existing parameters; re-register or adjust
  AppParameters to adopt the new default.
- Documentation rebuilt zh-primary: task-oriented operator guides under
  `docs/guide/` (installation, configuration, GUI tour, reports,
  monitoring/alerts, automation, SIEM, cache maintenance, troubleshooting),
  developer handover docs under `docs/handover/` (architecture guide and
  module map, PCE domain notes with source-graded vendor facts, development
  workflow), and rewritten references (CLI, REST API incl. previously
  undocumented filter/job-health endpoints, glossary). Legacy bilingual doc
  pairs were removed — English is retained as a slim README only — and the
  doc gates (docs_check bilingual semantics, coverage mapping, contract
  tests) were adapted to the new tree.


- Offline bundle / DB hardening: `_ADDED_COLUMNS` schema registry entries are now
  table-qualified (`("table", "column", "ddl")`) instead of column-name-only, closing
  a drift risk where two tables could share a column name. `install.sh`'s dependency
  refresh is now deterministic — the bundled Python runtime is restored to a pristine base and
  wheels are fully reinstalled (not merged/patched) on upgrade, with stale files left
  behind by the previous version cleaned up; the upgrade `rsync --delete` excludes
  (`config/`, `data/`, `logs/`, `reports/`, `python/`, `MIGRATED_FROM`, `uninstall.sh`)
  are now anchored to the transfer root so they can't accidentally match same-named
  paths nested deeper in the tree. `uninstall.sh` now preserves `data/` alongside
  `config/` by default; both are only removed with `--purge`. Docs: the upgrade SOP is
  aligned with actual installer behavior — the installer never restarts the service
  itself, so the documented steps now say so explicitly. The downgrade guard also
  falls back to the cache DB's `PRAGMA user_version` when the installed version
  string is unreadable (the uninstall-then-reinstall-older path), and the wrapper
  docs note that real operations need `sudo`. Windows: shipped PowerShell scripts
  now carry a UTF-8 BOM (PowerShell 5.1 misparsed the BOM-less files on CJK ANSI
  code pages), the bundle includes the Windows-only wheels (`colorama`,
  `win32-setctime`) that the Linux-side `pip download` silently skipped via
  environment markers, and `install.ps1` aborts on pip failure and runs the same
  `verify_deps.py --offline-bundle` post-install verification as Linux.
  `install.ps1` now also carries the same upgrade guards as `install.sh` —
  refuses downgrades unless `-AllowDowngrade` (version string with a cache-DB
  `PRAGMA user_version` fallback) and stops a running service before copying
  files — and its uninstall preserves `config\` and `data\` unless `-Purge`.
  `install.ps1` also creates the runtime dirs (`logs\`, `data\`, `reports\`)
  like `install.sh` does, and no longer fabricates a `MIGRATED_FROM` marker
  when reinstalling over a preserved `config\`/`data\` with no service present.
  `scripts/check_doc_coverage.sh` works again: retargeted to the split docs
  (`docs/reference/cli.md` for subcommands, `docs/getting-started.md` for
  deployment scripts); the analysis-module filename family was dropped as no
  longer operator-facing.
- `report traffic` now generates the new plain Traffic Flow Report (traffic facts only,
  no security scoring). Use `report security` / `report inventory` for the previous
  outputs; `--profile` on `report traffic` is deprecated.
- Trend and baseline-drift snapshots are now keyed per report profile
  (`traffic_security_risk`, `traffic_network_inventory`, `traffic_traffic`).
  The first run after upgrading has no previous baseline to compare against.
- Security report simplification (phase 2): the three former attack-summary chapters
  (boundary breaches, suspicious pivot behavior, blast radius, blind spots) and the
  hero key-findings block are consolidated into a single Findings & Actions chapter,
  with attack posture items merged by subject and quantified with real evidence text;
  the Lateral Movement chapter is trimmed to 4 summary tables (service view, fan-out
  sources, allowed lateral flows, attack paths), with host-level detail (IP talkers/
  pairs, bridge nodes, reachable nodes, app chains) trimmed from HTML (detail
  retained at the analysis layer and available in the XLSX export's Lateral
  Movement sheet); the
  Policy Decisions chapter folds sub-1% decisions into an "Other" row (with a note
  listing which decisions were folded) and now surfaces the audit-flags table
  (unmanaged-source allowed traffic); the Uncovered Flows chapter merges the port/
  service-gap view into one table with a Top Destination Apps column; the maturity,
  enforcement-readiness, and infrastructure-scoring sections each gained a
  plain-language "how to read this score" explanation; the dead mod05 (legacy IP
  host talkers) and mod10 (legacy allowed-traffic audit) modules were removed now
  that their outputs are covered by mod15 and mod02 respectively.
- Inventory report simplification (phase 3): refocused on asset/label governance —
  the traffic overview, traffic distribution, and bandwidth chapters are dropped
  from `report inventory` (still available via `report traffic`); the Cross-Label
  Matrix chapter keeps only the ENV/APP dimensions in HTML, with ROLE/LOC detail
  trimmed from HTML (detail retained at the analysis layer and available in the
  XLSX export's Cross-Label sheet); the Unmanaged Hosts chapter is
  merged to 3 tables, with the exposed-ports table gaining a Top Unmanaged Sources
  column; a date-range parsing fix means flows with no valid timestamps now show
  a single "N/A" instead of "N/A → N/A"; the Change Impact chapter is now wired to
  the real posture KPI snapshot — the first run after upgrading shows a "no
  previous snapshot" note, and subsequent runs render an actual delta table
  (previously this chapter never rendered deltas due to a snapshot key mismatch).
- XLSX export unification: the Audit, Policy Usage, VEN, and Traffic (all three
  profiles) XLSX exporters now build every sheet directly from the same
  `module_results` dict that drives the HTML report — no separate re-derivation
  or raw-dataframe recompute path, so HTML and XLSX are guaranteed same-source.
  Behavioral fixes that came with this: the Audit Correlations sheet, which was
  always empty under the old exporter, now carries real correlated-sequence/
  brute-force/off-hours data; the Policy Usage Unused Rules sheet now lists the
  complete unused-rule set from `module_results` instead of a separate
  recomputed-and-capped (500-row) query; the VEN XLSX sheets are renamed
  Lost Today / Lost Yesterday and now map correctly to the 24h/24-48h buckets
  (the old "Lost <24h" / "Lost 24-48h" sheet names were swapped relative to the
  data they contained); the Traffic XLSX gains the six Lateral Movement and four
  Cross-Label Matrix / three Unmanaged Hosts detail tables that phase 2/3 demoted
  out of HTML (see above), fulfilling the "available in the XLSX export" notes;
  the old from-raw-flows Top Talkers sheet is retired and superseded by the
  Lateral Movement sheet's `ip_top_talkers` table (same source, no duplicate
  recompute); every dataframe cell across all four XLSX exporters is now passed
  through the shared formula-injection guard (leading `=`/`+`/`-`/`@` neutralized)
  the same way the HTML exporters already were. Charts are an HTML-only feature —
  the curated XLSX workbooks keep only the Executive Summary chart (stacked-table
  sheets have no chart anchor point) and do not attempt chart parity with HTML.
- Report simplification (phase 5 — Audit / Policy Usage / VEN Status): the Audit
  report's Health, Users, and Policy Changes chapters now show only the 10 most
  recent events each in HTML (previously the full, up to 50-row, list), with a
  note pointing to the complete list; the XLSX export gained a Recent Events
  sub-table on each of those three sheets so the full (up to 50-row) list is
  still available there. Audit executive-summary KPI labels (and the XLSX
  Attention Required sheet) now resolve through their i18n key first, so zh_TW
  reports show real Chinese labels (e.g. "事件總數") instead of the English label
  leaking through; the traffic/VEN/policy-usage exec summaries, which already had
  localized labels, are unaffected. Embedded chart SVGs (used across audit,
  traffic, and policy-usage reports) no longer carry a `<metadata>` block
  (creation date/tool), for a small size reduction with no visual change. The
  Policy Usage report's Unused Rules chapter shows the first 50 rules in HTML
  (previously unbounded, up to the analysis layer's existing 1000-row cap) with a
  note giving the shown/total count and pointing to the full list in CSV/XLSX;
  the Hit Rules chapter is unaffected. The Policy Usage report's three separate
  Draft Policy Risk tables (visibility risk, draft conflicts, draft coverage) are
  merged into a single Top At-Risk Flow Pairs table with a new Risk Type column
  (each type keeps its own top-20 ranking); the by-subtype summary pills for all
  three categories are unchanged. The VEN Status report's Online chapter now
  shows a count plus a version-distribution summary instead of a per-host table;
  per-host online detail moved to the XLSX/CSV export only (the Offline / Lost
  Today / Lost Yesterday chapters, and the XLSX/CSV exports, are unaffected).
- Filter backend chain: the unified flow DataFrame (cache and report path) now
  carries `windows_service_name` and `transmission` flattened columns (empty
  string when the underlying flow has no value), enabling DataFrame-path
  filtering on cached/report data for the new filter keys below. This
  DataFrame-path filtering only applies to flows ingested at or after this
  release — rows cached before the upgrade were flattened by the old
  flattener and lack these columns, so an include filter on either key
  fails closed (matches nothing) until the flow is re-ingested.
- FilterBar v2: PCE-native three-column layout (Source / Destination / Service with
  is-not exclusion rows), AND/OR mode toggle with pill migration, source/destination
  swap, per-column category panels (Transmission is destination-only), and service
  input guidance (numeric input offers both/TCP/UDP with both as default; `-` extends
  to a range; text matches Process Name / Windows Service / Policy Services).
- The five GUI modals (instant report, scheduled report, saved query, traffic rule,
  bandwidth rule) no longer render bare Port / Protocol / Exclude Port fields; port
  and protocol filters are entered as FilterBar service pills. Saved configs with
  legacy scalar `port`/`proto`/`ex_port` are still read back as port pills and are
  normalized to `ports`/`ex_ports` tokens on next save.
- Known limitation (pre-existing): in OR mode the `any_*` filter keys remain
  single-valued on the backend, so multiple pills of the same category in the merged
  column still resolve to the last value.

### Removed

- **Windows as a host platform for the appliance itself.** illumio-ops now
  installs and runs on Linux only: the PowerShell installer, preflight and
  service-registration scripts, the NSSM service wrapper it bundled, and the
  Windows offline bundle (`...-offline-windows-x86_64.zip`) are all gone, and
  the build script no longer cross-downloads `win_amd64` wheels. **This does
  not change which workloads illumio-ops can manage.** Segmenting Windows
  servers is unaffected — Windows workload inventory, the Windows Service and
  process filters, the Windows admin-traffic rules, and the VEN OS breakdown
  in reports all work exactly as before. What changed is only where the
  appliance is installed, not what it can see or govern. Existing Windows
  installations are not migrated: stand up a Linux host and copy
  `config/config.json` and `data/` across. This makes the next release a major
  version (5.0.0).
- **The archive review database.** Investigating archived traffic used to
  mean loading a chosen date range into a separate review database before
  you could search it. That load step, its backing database, and the
  `pce_cache.archive_review_max_days` setting that bounded its size are
  gone — archive search now streams the daily archive files directly, no
  load required. **Any review database loaded under the old flow is now
  invalid: nothing reads it any more, and it can be deleted.**
  `archive_review_max_days` entries in an existing config are dropped on
  load, the same as the PCE-profile keys below.
- **PCE profiles.** They were only ever a credential switcher — nothing
  downstream of `config.api` knew a profile existed — while the cache,
  ingestion watermarks, archive files and schedules all carried one PCE's
  data with no marker saying which. Existing `pce_profiles` /
  `active_pce_id` entries in `config.json` are dropped on load and the
  appliance keeps running on whatever is already under `api`, which held
  the active profile's values. **If you had more than one profile, its
  credentials are not migrated anywhere — copy them out before upgrading.**
  Verified on a live appliance: the two keys are dropped when the config is
  read, but the file on disk keeps them until the next save rewrites it. So an
  operator who upgraded without copying first can still recover the other
  profile's credentials out of `config/config.json` — right up until the first
  settings save.


- The "past 7 days traffic trend" chart on the traffic-workload tab and its
  backing `GET /api/traffic/trend` endpoint were removed (operator verdict:
  no value). The KPI strip and traffic analyzer query on that tab are
  unchanged.

### Fixed

- Audit report tables now translate their 13 snake_case column headings
  (`COL_I18N` lacked the snake_case keys, so `t()` fell back to humanised English).
- The executive-summary grade KPI carries its semantic tone in every renderer,
  including the readiness report's own KPI strip, which bypassed the shared one.
- An app summary with no matching records still shows the searched date range
  on its cover instead of dropping it on the empty-result path.
- The rule-scheduler heartbeat test counts state writes instead of comparing
  file timestamps, which collided within one filesystem tick on CI.
- **Installing the offline bundle no longer uninstalls packages from the host's
  own Python environment.** The bundled interpreter is not marked
  externally-managed, so pip did not hold back from the host's user
  site-packages: installing the bundle's wheel set removed whatever the host had
  under `~/.local/lib/pythonX.Y/site-packages` for any package sharing a name
  with one of the bundle's — the packages ended up inside the bundle, and the
  host's copies were gone. On a machine where an operator had installed Python
  packages for their own use, a routine appliance install would quietly break
  them. The bundle now runs its interpreter with user site-packages switched
  off, in the installer, in the `illumio-ops` command it writes, and in the
  systemd unit, so it neither reads from nor writes to anything outside its own
  directory.

- Nine-column tables now print on their own landscape page instead of being
  squeezed onto A4 portrait. The audit report's user-activity table is the one
  that needs it: at portrait width its headers and values broke mid-word
  ("NOTIFICATI/ON_DETAIL", "principal_unreso/lved"). On a landscape page every
  value stays on one line, and the report is the same length as before.

- The audit report's nine-column user-activity table ran off the right edge of
  an A4 portrait page, taking the `severity` and `parser_notes` columns with it.
  The printed table's columns each had a width cap but nothing capped their
  total, so a table with long values in several columns could add up to more
  than the page. Portrait tables now cap each column tighter, which keeps every
  column on the paper; the trade-off is more wrapping inside narrow columns.
  Tables of ten columns or more already print on their own landscape page and
  are unaffected. Found by regenerating all eleven report types against live
  appliance data in both languages and checking every page.

- Bandwidth (Mbps) figures were computed as bytes × 8 ÷ 600 seconds — 600 being
  PCE's documented default for a field, `interval_sec`, that only ships on
  syslog/fluentd output and never on the REST query this tool actually reads,
  so that default was the only branch that ever ran. It divided a flow's
  entire byte total, often accumulated over days, by one 600-second sample;
  one real flow reported 176,640 Mbps. A bandwidth figure now reports one of
  three states: a point value when a genuine duration field is present, a
  lower bound (shown as "≥ N Mbps") computed against the flow's own observed
  span when it isn't — provably true, since PCE timestamps are
  second-resolution — or unavailable ("—", never "0.00 Mbps") when there are
  no bytes or no usable timestamps. Alerts and rule simulation now trigger on
  a lower bound that already reaches the threshold, and decline to evaluate —
  counting and reporting it, not silently skipping it — when the rate can't
  be established either way. The two report parsers, which previously
  disagreed by orders of magnitude on the same flow, now share one formula,
  and report statistics computed over a population that includes any bound
  are themselves flagged as bounds rather than presented as exact. On real
  appliance data the old and new maximums differ by roughly 135×, and,
  visible for the first time instead of hidden behind a plausible-looking
  number, about 94.5% of flows carry no byte counters at all and so have no
  computable rate. **Existing bandwidth alert thresholds were tuned against
  the old, inflated numbers and need to be re-tuned** — `scripts/bandwidth_basis_diff.py`
  compares each configured rule's old vs. new maximum against your own cache
  to help pick new ones.
- Operator-facing copy no longer carries the design prototype's reviewer notes.
  The v2 areas were ported from a mockup whose strings documented their own
  provenance — source file and line citations (`rules.py:515-525`), comparisons
  between the prototype and the previous interface, and `DESIGN-ADDED` markers —
  and those strings shipped verbatim into the production dictionaries. All three
  gates were green throughout, because the strings were structurally legal i18n;
  the defect was only visible by looking at the deployed screens. A guard test
  with an empty allowlist now rejects the whole class.
- The system area's "restart monitor" control never called the server. It showed
  "the daemon is managed externally, restart it from your service manager" no
  matter what, on the strength of a code comment asserting that no such route
  existed. `POST /api/daemon/restart` does exist, and under the standard
  `--monitor-gui` deployment it really does rebuild the scheduler — confirmed
  against a deployed appliance, which answered 200. Operators were told a
  falsehood and their restart never happened. The control now calls the route
  and tells 200, 409 (genuinely externally managed — the one case the old
  message was true), 429 (five per hour, reachable while tuning) and any other
  failure apart.
- The SIEM dead-letter queue's replay and purge controls reported success
  regardless of what the server said, and replay printed `[object Object]` where
  a count belonged: that endpoint answers with a per-item result list, and an
  entry that was already gone comes back as a failure inside an HTTP 200. Both
  now read the response, count what actually moved, and surface per-item errors.
  Stopping the GUI likewise now inspects its response instead of assuming it
  worked.
- `api`'s "these calls never throw" contract held only for HTTP statuses, not for
  the transport: a connection dropped mid-request rejected out of `fetch` and
  escaped, most visibly leaving a report generation's progress card on "running"
  forever, neither finished nor failed. Transport failures now fold into the same
  `{ok:false}` shape an HTTP failure produces.
- Area teardowns are registered before their mount awaits anything, so a mount
  that ends on an error card no longer leaves its command-palette entries behind
  for every other area; ten areas were affected. A static test now enforces the
  placement.
- Detaching the health rail releases its popover, instead of leaving a stale
  entry on the dismiss stack that swallowed the next Escape anywhere in the app.
- The rule-search note claimed the search covered every ruleset on the PCE. It
  filters the one ruleset selected above it.
- The live-appliance end-to-end test waited, after submitting the login form,
  for a condition the login page already satisfied, so it raced the login POST
  and failed on the page it never left. It now waits for the redirect.
- The v2 end-to-end harness provisions its own writable database location
  instead of depending on one that happened to exist on a developer machine,
  and `tests/conftest.py` no longer imports `src.*` at module scope, which
  worked under `python -m pytest` locally but not under CI's bare `pytest`.

- Frontend review remediation (2026-07-24 audit, all JS modules + SPA shell +
  CSS): 32 verified findings plus 7 defensive follow-ups. Correctness/silent
  failure: saveSettings no longer reports success or clears the unsaved-changes
  flag when the settings/security/TLS POSTs are rejected; the rules enable/disable
  switch now reflects its real state and persists (with the PUT endpoint fixed so
  a partial {enabled} update no longer wipes the rule's filters); module-log,
  cache/SIEM save, quarantine-lift, rule-scheduler delete, PCE-profile actions and
  dashboard queries surface errors instead of showing empty/false-success; the
  event viewer's load-more no longer duplicates rows on page overlap; several
  handlers guard against double-submit. Security: PCE API key/secret, allowed-IPs,
  rule-scheduler ids and Top10 date cells are now HTML-escaped. i18n: hardcoded
  strings (DLQ label, alert-channel subtitles, rule-type badges, KPI/status
  labels, error messages, aria-labels) routed through the translation layer; the
  object browser pager uses ASCII parentheses. Accessibility: log/object-browser
  modals manage focus and Escape; overview tiles, filter pills and rule-scheduler
  cells are keyboard-operable (role/tabindex + Enter/Space); login errors announce
  via role=alert; the module-log close button's broken markup is repaired. CSS:
  custom select dropdown arrow restored (background-color instead of the
  background shorthand); dead .btn:disabled rule removed; the fixed settings
  save-bar reserves bottom space so it no longer overlays the last control.

- Report subsystem review remediation (2026-07-24 audit, all 11 report types +
  shared pipeline): fixed 48 verified findings plus 7 defensive follow-ups.
  Data-correctness: the readiness estate "PB-uncovered" KPI no longer
  double-counts cross-app flows; the audit report's API fallback no longer caps
  silently at 500 events or ignores end_date (uses the windowed fetch_events);
  the unmanaged-hosts "Top Sources" column no longer renders blank from a
  numeric-vs-string protocol mismatch; policy-resolver protocol names map
  ICMP/GRE/ANY correctly (were all labelled TCP) and proto-only services are no
  longer dropped; the L007 port-name map no longer clobbers DB service names;
  the policy-usage Hit Rate pill now reads the module that actually produces it;
  rule-hit-count cleanup no longer silently drops un-enriched rows; the B003
  distinct-host count and B009 cross-env NaN handling are corrected; mod03
  connection sums are labelled Connections (not Flows). Truncation disclosure
  (the project's recurring class): every silently capped table — traffic Audit
  Flags, Baseline Drift, exposed vulns, unlabeled workloads, ransomware host /
  investigation lists, policy-usage hit/unused rules and draft-PD counts,
  app-summary baselines, and the max_results raw-flow cap — now discloses "top N
  of M" or a floor/limited-analysis caveat instead of implying completeness.
  i18n: untranslated headers and hardcoded English (mod14 infra tables, readiness
  recommendation/factor headers, findings "how to read" text, VEN chart titles,
  RHC enabled/Any/All-Services cells, policy-diff KPI units, ransomware error
  strings) are routed through the translation layer. Security: report-email and
  VEN policy-sync HTML now escape PCE-derived values. Robustness: NaN byte/
  bandwidth cells, naive VEN heartbeats, null RHC date ranges, and deep
  lateral-graph recursion no longer crash or misrender; ransomware workloads
  dropped by the enrichment cap are marked data-unavailable rather than clean.

- Scheduler review remediation (2026-07-24 audit): cron report schedules
  now fire on their first evaluation — previously `get_next_fire_time`
  was seeded with no previous run, so any tick landing past the trigger
  second computed the NEXT occurrence and the schedule never self-fired
  until the daemon restarted at exactly the right instant (Critical). A
  failed report run no longer advances the schedule's last-run time and
  no longer retries every 60s: failures are recorded with an exponential
  backoff (60s doubling to a 1h cap) that clears on the next success.
  Report-schedule create/update endpoints now validate `cron_expr`,
  `schedule_type`, `hour`, `minute`, and `day_of_month`, returning 400 on
  malformed input instead of storing an unrunnable schedule that silently
  never fires; rule-schedule create validates `type` the same way.
  Monthly schedules with `day_of_month` beyond the month's length (e.g.
  31 in February) clamp to the last day. An expired one-time rule whose
  PCE disable fails is kept and retried rather than being dropped while
  still enabled on the PCE. Report retention (`max_reports`) is now scoped
  per schedule via a metadata sidecar stamp, so two schedules sharing a
  report_type and output directory no longer prune each other's history.
  The tick save-state path tolerates a schedule missing its `id` without
  aborting the rest of the tick.


- Traffic-query review remediation (2026-07-24): the traffic analyzer
  no longer returns silently empty or under-counted results when a draft
  policy-decision filter is set on a cache-covered window (cache flows
  carry no draft PD, so the client-side filter dropped every row — the
  query now bypasses the cache to the API). A silently-failed hybrid gap
  fetch (0 rows plus last_fetch_error) is no longer mislabelled as a
  successful cache read; it falls back to the full API so the failure
  surfaces. Hybrid gap+cache results are deduped by flow identity to
  avoid double-counting a flow straddling the cache boundary; cache
  bypass now also covers native-only actor-group/ams filter keys. The
  residual scalar port/proto include filter fails closed on an
  unparseable value. The live query window (`mins`) is clamped to
  5..10080 minutes with a typed 400 on non-numeric input; archive
  queries against an unloaded review DB return a not_loaded flag so the
  UI shows "import a review DB first" instead of "no traffic". A
  malformed exclude CIDR/range no longer empties the cache-served report
  table, and the workload checkbox href is escaped.


- Alert-chain review remediation (2026-07-24 audit): cache-deployment
  traffic/volume rules now evaluate the full threshold window instead of
  the per-poll increment (a 30s-cycle deployment effectively watched a
  30-second window and under-alerted); count-type event rules no longer
  emit empty-shell alerts without fresh matches; threshold_window is
  capped at 24h with history retention following the largest window;
  windowed rules exclude flows with missing timestamps. The alert DLQ
  now survives skipped-only cycles (missing channel config no longer
  loses queued alerts), only real delivery attempts consume the 3-try
  budget, buckets are capped at 100 entries, multi-entry replays merge
  on the youngest attempt count, and the LINE self-cooldown reports
  skipped instead of failed. The plain-text email part is no longer
  truncated at the LINE 4500-char cap. The event poller's watermark
  overlap defaults to 300s (was 60s; configurable via
  events.overlap_seconds, clamped 60-900) to survive PCE indexing lag.
  Corrupt cooldown timestamps log a warning before the one-shot bypass.
- Event-tips wording verified against the official manuals:
  sec_policy.create now says policy is recomputed for the affected
  workloads (not "pushed to all VENs"), and the two NEN heartbeat tips
  are marked as field-observed semantics absent from the official event
  list. Cooldown=0 (disabled) and the DLQ/throttle design trade-offs
  are documented in the GUI help and operator guide.


- Report content polish (visual review sweep): pie charts use fixed
  semantic decision/severity colors (order-based palette rendered 98%
  potentially-blocked traffic in green) with sub-3% slice labels moved
  to a full legend; the traffic mod02 intro explains the unknown
  decision bucket and exec summaries carry all four decision buckets;
  trend comparisons warn when the previous snapshot predates the
  unknown-decision basis; rule hit count tables put hit metrics before
  long text columns and its KPI cards render horizontally; printed
  reports expand horizontally-scrolled tables instead of cutting them;
  exec KPI strips no longer collide at mail-client widths; readiness
  queue actions match each row's blocking factor; unmanaged sources are
  classified internal/public with public flagged red; report fonts are
  embedded as data URIs; trend delta counts render as integers.
- Error-swallowing sweep (repo-wide triage of 296 handlers): ransomware
  posture enrichment failures no longer render as a falsely-clean zero
  (warning + `enrichment_error` marker + no cache write + `?` in the VEN
  report); TLS overview reports `check_failed` instead of a healthy
  default when cert inspection throws; unparsable rule hit-count CSV rows
  are excluded with a report note instead of counting as 0 hits (feeding
  the cleanup list); corrupt snapshot files, capacity stat failures and
  corrupt cached payload rows now log warnings; the VEN summary job raises
  on PCE fetch failure instead of writing 0/0 as truth.


- Job Health no longer accumulates false alarms from renamed or disabled
  jobs: the store is pruned to the actually-registered job set at scheduler
  startup, and sub-minute intervals render as seconds (siem_dispatch showed
  a rounded-minute figure before).
- The posture tile's stale indicator now anchors to the daily traffic
  snapshot date (`source_date`, 26h threshold) instead of the 10-minute
  recompute timestamp, so a stalled snapshot actually greys the tile.
- Rule schedule ticks no longer rewrite the shared `logs/state.json` every
  cycle when nothing changed; pure last-checked heartbeats persist at most
  every 15 minutes, while actions, errors and membership changes still
  write immediately. The per-schedule error text recorded by the engine is
  now returned by the schedules API and shown as a hover title on the
  Last-run cell.
- All six openssl subprocess calls in the GUI TLS helpers carry timeouts;
  a hung openssl no longer wedges the TLS renew job or dashboard overview.
- GUI action buttons no longer report "completed" when the API returned a
  failure: rate-limit (429) and other error responses are logged and
  toasted with the actual message. The test-alert limit was raised from 10
  to 30 per hour to fit per-channel testing.
- `docs_check.py --frontmatter` now flags `verified_against` entries whose
  repo path no longer exists (dangling references previously survived until
  manual review).
- Rule-scheduler note cleanup now recognizes the GUI's alarm-clock (U+23F0)
  one-time tag prefix in both the PCE description strip and the CLI display
  truncation: GUI-created one-time schedule notes were never cleaned up on
  delete or expiry (the strip patterns only matched the CLI's hourglass and
  the shared calendar prefixes) and stayed on the rule's description
  forever. Pre-existing leftover tags are not retroactively cleaned —
  re-create and delete a schedule on the affected rule to clear them.
- `siem.dlq_max_per_dest` is now enforced: each quarantine write prunes the
  oldest dead-letter entries beyond the per-destination cap (ring-buffer
  semantics, logged) instead of letting a persistently failing destination
  grow the DLQ without bound.
- Pipeline health no longer reads green when SIEM is enabled but idle (no
  enabled destination, or ingest has data while nothing was enqueued for
  24h) — such states now surface as warn with a `siem_idle` flag.
- Periodic cache jobs (traffic aggregate, retention, archive) never fired on
  frequently-restarted deployments: IntervalTrigger schedules the first run a
  full interval after startup, so the 24h archive/retention jobs kept being
  pushed out and `data/archive` stayed empty while the DB grew unbounded. All
  three now get a staggered near-term first run like the ingest jobs.
- Policy Resolver report always produced "no resolvable ACTIVE policy": scope
  filtering compared actor label hrefs against scope label hrefs (role-type
  actors never match), deny rules were never expanded (rows now carry an
  `action` column: allow / deny / override_deny), and actor-level
  `exclusion: true` entries were unioned instead of subtracted.
- Rule Hit Count report rendered bare actor type names (Label/IPList) instead
  of object names — the enrichment now warms the label cache before resolving;
  missing CSV descriptions no longer render a literal `nan`.
- VEN report policy-sync badge treated the real-world `applied` state as
  unsynced (red) because it only recognized `synced`.
- API layer hardening (phase B-1): collection GETs detect the PCE 500-item
  page cap from response headers and fall back to an async job for the full
  collection instead of silently working from a truncated inventory (if the
  async fallback itself fails, the truncated data is kept and an error is
  logged — reports do not fail on this residual path); async
  traffic-query result download failures now raise `AsyncDownloadError`
  instead of reporting zero flows (rule hit count could mark every rule
  unused); inventory getters gained `raise_on_error` and the policy diff /
  policy resolver reports fail loudly on PCE errors instead of emitting
  "everything was deleted" diffs; all GUI route handlers close their
  `ApiClient` (connection-pool leak); POST is excluded from urllib3
  auto-retry (a read-timeout retry could double-execute provision/create) —
  a POST 429 gets one manual retry honoring `Retry-After`; async job polling
  treats `cancel_requested`/`cancelled`/`canceled` as terminal failure states;
  CSV export polling uses the same 900s budget as other async queries; label
  cache writes skip entries missing `href` instead of a KeyError rolling back
  the whole batch. Truncation detection is anchored to the 500-item cap:
  on filtered queries (e.g. `workloads?managed=true`) the PCE reports the
  unfiltered total in `X-Total-Count` (verified on PCE 25.2.40), which
  previously false-positived every call below the cap. Fallback results are
  memoized process-wide for 5 minutes and failures back off for 10 minutes,
  so per-request `ApiClient` instances (GUI routes) cannot flood the PCE
  with one async job per request.
- Label cache refresh is now build-then-swap: readers keep seeing the old
  cache during the fetch (previously a force refresh cleared the caches
  first, so concurrent requests saw an empty cache mid-refresh), any failed
  collection leaves the shared caches completely untouched, and the
  exception-rollback snapshot (which could overwrite a concurrent update)
  is gone.


- Report generation no longer produces a silent empty/partial report when the PCE
  traffic query fails. `execute_traffic_query_stream` swallows a PCE failure (submit
  406, poll timeout, download error) into an empty yield and records it on
  `api.last_fetch_error` — the ingest and analyzer paths already surface this, but the
  report generator's traffic fetch did not, so a failed query looked identical to a
  genuine 0-row result. The report path now checks `last_fetch_error` after every PCE
  call (full and hybrid-gap fetches) and raises `TrafficQueryError`, matching
  `analyzer._raise_if_query_fetch_failed`; a failed hybrid gap fetch can no longer
  silently degrade to cache-only. Cache-only reads never call the PCE and are unaffected.
- `siem status` / `siem replay`: a schema mismatch or DB corruption (`OperationalError`)
  is no longer masked by the first-run zero-count fallback — only a genuinely missing
  cache DB (`no such table` / `unable to open database file`) takes the zero-count
  path; anything else now surfaces the real error and exits non-zero.
- Display-layer fixes (phase 4): actor names resolve to readable text instead of a raw
  Python dict literal across the report layer and the Rule Scheduler CLI — `ams` now
  renders as "All Workloads" (CLI live-view truncation width widened from 12 to 15 so
  it isn't cut mid-word), and any other unrecognized actor shape falls back to a
  human-readable `key:href-tail` form (or the shape's key names) rather than printing
  the dict.
- Attack posture badge removed from the GUI Reports list (it duplicated the Dashboard's
  Security Posture score without adding information); the underlying data chain
  (`attack_summary_counts`, the `reports.py` API field, email rendering) is untouched —
  only the reports-list badge markup and its now-orphaned i18n key were removed.
- Findings from the draft-policy rules (R01-R05) now render under a translated
  "Draft Policy" / "草稿 Policy" category card in the Security & Risk report instead of
  falling back to the raw internal category key.
- Port-value columns (`Port`) in HTML report tables no longer get a thousands
  separator (e.g. `8080`, not `8,080`); count columns that merely mention "port"
  (`Unique Ports`, `Top Hit Ports`, ...) are unaffected and keep grouping.
- Policy Diff and App Summary HTML reports gained a print/PDF button (they previously
  had no sidebar and no way to trigger print from the page); a guard test now scans
  all six HTML exporters for the button so this can't silently regress again.
- Long unbreakable strings (e.g. a 100+ character hostname) in report tables now wrap
  inside the cell on screen instead of forcing horizontal scroll; print layout was
  already unaffected and remains untouched.
- The GUI reports and dashboard endpoints were silently dropping the `ports` /
  `ex_ports` / `services` / `ex_services` FilterBar keys before forwarding to the
  analyzer — the filter pills appeared active in the UI but had no effect on the
  results. These keys are now forwarded like the rest of the filter set; a static
  source-contract test now checks every endpoint's forward-whitelist against the
  full filter key set so this class of silent-drop regression can't recur.
- Rule Hit Count HTML report: was missing the "print to PDF" sidebar button that
  every other report family has; it now renders it. The print-button guard test
  now scans all HTML exporter sources, so no report family can ship without it.

## [4.1.0] — 2026-06-21

### Changed

- Version management refactor: `src/__init__.py` `__version__` is now the
  single source of truth; offline bundle names are clean semver
  (`illumio-ops-<X.Y.Z>-offline-...`, or `<X.Y.Z>+<short-hash>` for dev builds)
  via `scripts/resolve_version.sh` instead of `git describe`.
- Added `scripts/bump_version.sh` to bump `__version__`, seed a CHANGELOG
  section, commit, and tag in one step.
- Retired the `-topic-slug` codename convention in favour of plain semver.

## [4.0.0] — 2026-05-23

### Changed

- UI/UX Modern SaaS overhaul, security-audit remediation, and timezone-aware
  datetime refactor. Tagged `v4.0.0-secure-modern-saas`; this entry backfills
  the 3.27.0 → 4.0.0 gap. See the git tag and history for the full commit set.

## [3.27.0-docs-refactor] — 2026-05-15

Documentation refactor — restructured the entire `docs/` tree to a 22-pair
bilingual layout mirroring `src/` modules, established YAML frontmatter
hygiene, added a bilingual audit tool, and removed 14 legacy doc pairs whose
content had drifted from the codebase.

### Documentation

- Restructured `docs/` to a 22-pair bilingual tree mapped to `src/` modules
- New entry point: `docs/INDEX.md` / `docs/INDEX_zh.md` with 4 reader-role entries (Operator / Developer / Integrator / Auditor)
- All docs now carry `last_verified` + `verified_against` YAML frontmatter
- Added `scripts/docs_check.py` audit tool (bilingual / freshness / links / frontmatter checks; `--exclude` glob support)
- 14 legacy doc pairs replaced; audit trail at `docs/_meta/migration-audit.json` (70 claims documented across 14 sources)
- `README.md` and `README_zh.md` slimmed to ≤100 lines, point to `docs/INDEX.md`
- 5-layer cross-linking model on every doc (language switch / breadcrumb / Related Docs / inline / INDEX entry)

### Breaking

- Removed `docs/Installation{,_zh}.md`, `docs/UPGRADE{,_zh}.md`, `docs/User_Manual{,_zh}.md`, `docs/Report_Modules{,_zh}.md`, `docs/Security_Rules_Reference{,_zh}.md`, `docs/SIEM_Integration{,_zh}.md`, `docs/Architecture{,_zh}.md`, `docs/PCE_Cache{,_zh}.md`, `docs/API_Cookbook{,_zh}.md`, `docs/Glossary{,_zh}.md`, `docs/Troubleshooting{,_zh}.md`, `docs/cli-command-map{,_zh}.md`, `docs/fonts-vendoring{,_zh}.md`. External links to these paths will 404 — use `docs/INDEX.md` to find new locations.

### Documentation hygiene findings (legacy doc claims found wrong)

The refactor surfaced these stale claims in legacy docs (full list in `docs/_meta/migration-audit.json`):

- PDF generation: legacy claimed ReportLab; current is HTML + browser-native `window.print()` (commit `92143a6`)
- Multi-PCE dashboard switcher: legacy referenced widget; not in current `index.html`
- SIEM `format: json`: legacy claimed `JSONLineFormatter`; current is `NormalizedJSONFormatter` (commit `edda47b`)
- SIEM endpoint: legacy used single `endpoint: "host:port"`; current splits into `host` + `port` (commit `7035f50`)
- `/health` endpoint: legacy referenced; actual is `/api/status`
- PCE cache path: legacy showed `cache/`; actual is `data/pce_cache.sqlite` (commit `a88e823`)
- CLI subcommands: legacy `pce`, `tls`, `rule-scheduler` as top-level CLI commands → actually only via interactive `shell` menu
- Offline bundle: legacy claimed pre-built `dist/`; `dist/` is empty, requires `scripts/build_offline_bundle.sh`

---

## [3.26.0-i18n-architecture] — 2026-05-09

i18n architecture refactor — consolidated three parallel translation
subsystems into one source of truth, retired the runtime regex auto-translator,
parameterized language at the call site, and migrated rule storage from
rendered text to keys. 35 commits, 22-task plan executed via
subagent-driven-development.

### R1 — Single Source of Truth

- Absorbed 467 only-`STRINGS` keys + 141 overlap differences into
  `src/i18n_*.json` (now ~2,767 keys per locale). `migrate_strings_to_json.py`
  drives the migration and is idempotent.
- Replaced 815-line static `_StringMap` literal with `_StringsView` thin
  wrapper that delegates to `t()` for JSON-backed keys and keeps a small
  runtime overlay (~198 dynamic-write keys for `rpt_cat_*` / `rpt_rule_*`).
- 9 HTML exporter callsites unchanged — the wrapper preserves the
  `STRINGS[k].get(lang)` shape they depend on.

### R2 — Glossary + Strict Prefixes Externalized

- New `src/i18n/data/glossary.json` is the single SoT for English terms
  that must remain English in zh_TW (Block, Allow, Manage, Unmanage, PCE,
  VEN, Workload, Service, Port, Policy, Ringfence, App, Label, SMTP,
  Online, Offline, Ruleset, Enforcement). 16 entries with explicit
  forbidden Chinese substitutes for programmatic detection.
- `_STRICT_PREFIXES` (28-element tuple) and the 2 humanize exceptions
  (`event_label_`, `cat_`) moved to `src/i18n/data/strict_prefixes.json`.
- `_translate_text()` regex chain (46 substitutions) retired from the
  `t()` runtime hot path — `_build_messages` is now a pure dictionary
  lookup. The function stays callable for the precompute migration script.
- AST-walking guard test asserts `_build_messages` no longer invokes
  `_translate_text`.
- Audit `Cat E` aligned with `glossary.json` SoT.

### R3 — `t(key, lang=...)` Parameter

- `t()` accepts an explicit, keyword-only `lang=` argument. Falls back to
  the process-global language when omitted (backward-compatible).
- `report_generator.py` and `gui/routes/events.py` no longer call
  `set_language()` — both thread `lang=` through 17+ `t()` calls. Removes
  the global-mutation race in concurrent rendering.
- New `tests/test_i18n_set_language_callers.py` lint guard: `set_language`
  is bootstrap-only (allowed in `src/config.py`, `src/i18n/`, and CLI
  startup; banned everywhere else).

### R4 — Rules Persist Keys, Not Text

- Rules schema accepts `desc_key` / `rec_key` fields. `ConfigManager.load()`
  resolves them via `t(key, lang=lang)` at read time; `save()` strips
  rendered `desc` / `rec` when keys are present. Disk holds keys as the
  canonical source.
- `_heal_stale_rule_i18n()` self-heal removed — its logic absorbed into
  the new `_resolve_rule_keys()` for backward compat with legacy
  `[MISSING:*]` markers.
- `migrate_rules_to_keys.py` upgrades older config.json rules in place;
  idempotent.

### Performance + Quality

- 217 pre-existing zh_TW glossary violations remediated (Manage→管理 (38),
  Allow→允許 (30), Block→封鎖 (21), Workload→工作負載 (19), Offline→離線
  (19), Policy→政策 (16), Label/Labels→標籤 (30), Service→服務 (12), …).
- Module-load cost on `report_i18n` dropped from ~86ms to ~9ms via
  `_StringsView.overlay_items()` for COL_I18N construction.
- `_ZH_EXPLICIT` (1,430 entries) lazy-loaded via PEP 562 `__getattr__`
  instead of eager module-level import.
- 4 pre-existing mypy errors on the i18n surface cleared (no `# type: ignore`
  suppressions — proper renames).
- `audit_i18n_usage.py` exits 0 across all 9 categories.

### Tests

- 1027 passing, 0 xfail (down from 1 xfail at the end of the 22-task
  plan — glossary remediation closed it).
- New tests: `test_i18n_strings_parity`, `test_i18n_lang_param`,
  `test_i18n_glossary`, `test_i18n_strict_prefixes`,
  `test_i18n_set_language_callers`, `test_i18n_translate_text_audit`,
  `test_i18n_consumers_smoke`, `test_config_rule_keys`,
  `test_report_generator_lang_param`, `test_gui_routes_lang_param`,
  plus subprocess tests for the 3 migration scripts.

### Migration

Users on older config.json files: run
`python scripts/migrate_rules_to_keys.py --config <path> --write` to
upgrade rule storage. The script is idempotent.

### R3 follow-up — Full lang= threading audit (TA1–TA4, TB1–TB3, TC1–TC3)

A subsequent codebase-wide audit identified ~256 additional `t()` calls in
non-CLI code paths that still relied on the process-global lang. All were
migrated across 10 follow-up tasks (10 commits, 2026-05-10):

- **GUI routes** (TA1–TA4, ~108 calls): `gui/routes/{reports,actions,rules,events,rule_scheduler,dashboard,config,admin,auth}.py`, `gui/_helpers.py`, `gui/__init__.py`, `pce_cache/web.py`, `siem/web.py`. Each handler now reads `lang` from the request (JSON body or session) and threads it explicitly. `gui/__init__.py` adds `_request_lang()` helper for `before_request` hooks.
- **Schedulers + alerts** (TB1–TB3, ~75 calls): `report_scheduler.py` adds `lang` to schedule schema (backward-compatible); `RulesEngine` accepts `lang` in `__init__`; alert plugin `.send()` and `metadata.resolved_*()` accessors gain keyword-only `lang` parameters.
- **Analysis modules** (TC1–TC3, ~114 calls): module adapter framework in `src/report/analysis/__init__.py` auto-detects `lang` support via `inspect.signature`; 10 traffic + policy_usage modules now accept `lang`; report generators (`html_exporter`, `ven_status_generator`, `policy_usage_generator`, `audit_generator`) thread `self._lang` through all internal `t()` calls.

**Final state:** 0 unmigrated `t()` calls in non-CLI `src/`. CLI menus deliberately retain global lang (single-process deployment, lang set at bootstrap from config). Tests still 1027 passed; audit exit 0.

### Plan + Implementation Status

- Plan: `docs/superpowers/plans/2026-05-09-i18n-architecture-refactor.md`
- 22 plan tasks complete (T1–T22), plus 5 first-round follow-ups (P1 glossary,
  P2 mypy, P3 perf, P4 docs, P5 push) and 10 audit-driven follow-ups
  (TA1–TA4, TB1–TB3, TC1–TC3). All commits on `main`.

## [3.25.0-tracks-abcd] — 2026-05-07

UX/CLI/Report/Email global-assessment sprint — Tracks A, B, C, D were
planned, implemented, and merged to `main`. All 16 assessment cards
(a1–d3) reached the ≥2 rubric target; sprint closed. Track E (Flask →
FastAPI/Starlette + SSE migration) was gated and dead-lettered as
over-engineering once a1/c1 reached ≥2 through cheaper paths.

### Track A — Visual System

- Vendored variable woff2 fonts: Space Grotesk (header), Inter (body),
  JetBrains Mono (mono) — ~140 KB total, served from `src/static/`.
- Migrated GUI `--header-font` / `--body-font` / `--mono-font` and
  `templates/login.html` to the new vendored families.
- D.3 signal palette applied across surfaces:
  `success #2D9B5E`, `warning #C47A00`, `danger #D93025`, `info #0077CC`.
- Email CTAs and `chart_renderer` adopt the same palette so reports,
  GUI, and email stay visually consistent.

### Track B — CLI Output Layer

- New shared helpers:
  - `src/cli/_exit_codes.py` — sysexits.h-aligned exit code map and
    `exit_for_exception()` dispatcher; SIGTERM now exits 143.
  - `src/cli/_output.py` — `echo_info` / `echo_warning` / `echo_error`
    / `echo_json`, plus `is_json` / `is_quiet` / `is_verbose` flag
    accessors with TTY / `NO_COLOR` awareness.
- 20 commands migrated across `cache`, `rule`, `workload`, `status`,
  `report`, `monitor`, `gui`, `siem`, `config` to the new helpers.
- Top-level excepthook routes uncaught exceptions through the typed
  exit-code dispatcher so error reporting and shell wrappers behave
  consistently.

### Track C — CLI Entry Unification

- `did-you-mean` suggester at the root: `_GroupWithSuggestions`
  overrides `resolve_command` and surfaces close subcommand matches
  for typos.
- `report generate-{traffic,audit,ven-status,policy-usage}` verb
  aliases; bare-noun forms still work but emit a deprecation hint.
- Explicit `illumio-ops shell` subcommand for the interactive REPL;
  bare invocation now hints rather than silently falling through.
- `illumio-ops completion install [bash|zsh|fish]` for shell
  autocompletion install.
- Dispatcher heuristic: when `argv[1]` does not start with `-`, route
  to click — including unknown names — so typos benefit from
  `did-you-mean` instead of argparse's `unrecognized arguments` error.
- New entry-equivalence reference: `docs/cli-command-map.md`.

### Track D — Email Quick Patches

- `multipart/alternative` with plaintext fallback (`reporter.py`
  dual-render path) so non-HTML mail clients render a usable text
  body.
- Bulletproof CTA buttons with MSO/VML conditional wraps for Outlook.
- Per-issue severity badge inline component wired into 4 sections
  (the `Why` block of each issue type).
- Inline runbook link wired into 4 sections (the `Action` block).
- Caught and fixed a real bug: `_gui_base_url()` was missing
  `web_gui.public_url` config-key fallback.
- MJML pipeline intentionally **not** adopted — for 3 templates
  totalling ~3 KB, adding a Node.js dependency is YAGNI; manual
  patches reach the same rubric target.

### Tools

- `scripts/a6_https_smoke.py` — DevTools-driven HTTPS layout-break
  smoke verifier (Playwright + Chromium); confirmed Track A vendoring
  resolved hypotheses 1–3 of the a6 hand-off (0 mixed-content, 0 page
  errors, 0 network failures, fonts all local-loaded).

### Verified

- Tests: 968 passed, 1 skipped (the pre-existing `test_i18n_audit.py`
  skip is unrelated to this sprint).
- Assessment §3 rubric: all 16 cards (a1–d3) at ≥2.
- 0 regressions across CLI / GUI / Report / Email surfaces.

## [3.24.0-h6-cli-menus] — 2026-05-02

H6 sub-plan from Batch 4 — final code-review-fixes item: split
`src/settings.py` (2218 lines, a grab-bag of CLI wizard menus + event
catalog data) into focused modules. The misnamed `settings.py` is gone.

### Added
- `src/settings/__init__.py` (47 lines) — backwards-compat shim that
  re-exports every public symbol so all `from src.settings import X`
  keep working unchanged.
- `src/events/catalog.py` — `FULL_EVENT_CATALOG`, `ACTION_EVENTS`,
  `SEVERITY_FILTER_EVENTS`, `DISCOVERY_EVENTS`, `EVENT_DESCRIPTION_KEYS`,
  `EVENT_TIPS_KEYS`, plus the catalog builder + override dicts. Catalog
  now lives next to the existing `src/events/` package, not buried in
  `settings`.
- `src/cli/menus/` package — interactive wizard functions, one file each:
  - `_helpers.py` — `_menu_hints`, `_wizard_step`, `_wizard_confirm`,
    `_tz_offset_info`, `_utc_to_local_hour`, `_local_to_utc_hour`,
    `_empty_uses_default`
  - `event.py` — `add_event_menu`
  - `system_health.py` — `add_system_health_menu`
  - `traffic.py` — `add_traffic_menu`
  - `bandwidth.py` — `add_bandwidth_volume_menu`
  - `manage_rules.py` — `manage_rules_menu` + `_parse_manage_rules_command`
  - `alert.py` — `alert_settings_menu`
  - `web_gui.py` — `web_gui_security_menu`, `_web_gui_tls_menu`,
    `_clear_screen`
  - `report_schedule.py` — `manage_report_schedules_menu`
  - `_root.py` — `settings_menu` (top-level wizard)

### Changed
- `tests/test_wizard_default_enter.py` — `safe_input` patches updated
  to target the new module locations (`_traffic_module.safe_input`
  / `_bandwidth_module.safe_input`) since the new modules import at
  module level rather than lazily.

### Removed
- `src/settings.py` (the 2218-line monolith). `src/settings/_legacy.py`
  was used as a transitional shim during Tasks 5-10 and is now deleted.

### Verified
- Tests: 824 passed, 1 skipped.
- i18n audit: 0 findings.
- mypy strict on the typed core: 0 errors.
- Catalog baseline snapshot guarded every move; no drift detected.

## Batch 4 (H4 + H5 + H6) summary

The three large refactors are complete; Batch 4 of the 2026-05-01 code
review is done. Combined impact:
- `src/i18n.py` (2275 lines) → package with 338-line engine + JSON data.
- `src/gui/__init__.py` (3821 lines) → 627-line shell + 9 Blueprints
  (~2720 lines total) + `_helpers.py` (871 lines).
- `src/settings.py` (2218 lines) → 47-line shim + `src/cli/menus/`
  (10 files, ~2100 lines total) + catalog moved to `src/events/`.

Net structural improvement: 8000+ lines of code that lived in three
giant files now live in 25+ focused modules. Public APIs unchanged;
all test coverage preserved.

## [3.23.0-h5-gui-blueprints] — 2026-05-02

H5 sub-plan from Batch 4: split `src/gui/__init__.py` (3821 lines, 76 routes
in one giant `_create_app` factory) into Flask Blueprints organised by topic.

### Added
- `src/gui/_helpers.py` (871 lines) — shared utilities (`_ok`, `_err`,
  `_err_with_log`, `_redact_secrets`, `_validate_allowed_ips`, TLS helpers,
  chart-spec builders, etc.). Re-exported from `src.gui` for backwards
  compat.
- `src/gui/routes/` package with 9 Blueprint factories (each
  `make_<topic>_blueprint(cm, csrf, limiter, login_required) -> Blueprint`):
  - `auth.py` (5 routes) — login/logout/CSRF/index
  - `dashboard.py` (10 routes) — dashboard charts, status, UI translations
  - `config.py` (10 routes) — settings, security, PCE profiles, TLS
  - `rules.py` (9 routes) — rules CRUD
  - `events.py` (4 routes) — events viewer + catalog
  - `reports.py` (15 routes) — reports + report-schedules
  - `actions.py` (10 routes) — quarantine, run-once, debug, test-alert,
    best-practices, test-conn, workloads search
  - `rule_scheduler.py` (10 routes) — rule scheduler + log history
  - `admin.py` (3 routes) — logs, shutdown
- 1 residual app-level route (`api_daemon_restart`) stays in
  `_create_app` because it reads module-level `_GUI_OWNS_DAEMON` /
  `_DAEMON_RESTART_FN` state assigned by `cli/_runtime.py`.

### Changed
- `src/gui/__init__.py` shrunk from **3821 lines → 627 lines**.
- Endpoint names gain Blueprint prefix (e.g. `auth.api_login`,
  `dashboard.api_status`). `security_check` and `login_manager.login_view`
  updated to use the new prefixed names; literal-path checks unaffected.
- `tests/test_web_security_contracts.py`, `tests/test_gui_dashboard.py`,
  `tests/test_gui_rules.py` — monkeypatch targets follow symbols into
  their new Blueprint modules.

### Verified
- Tests: 824 passed, 1 skipped (no behaviour change).
- Route-map baseline snapshot test guarded every Blueprint move.
- i18n audit: 0 findings; mypy strict on the typed core: 0 errors.

## [3.22.0-h4-i18n] — 2026-05-02

H4 sub-plan from Batch 4 of the code review: convert `src/i18n.py`
(2275 lines, dominated by ~2000 lines of literal Chinese-translation
data) into the package `src/i18n/` with engine code in `engine.py`
(~340 lines) and data in `data/*.json` (~78 KB across four JSON files).
Public API (`t`, `get_messages`, `set_language`, `get_language`)
unchanged; 59 importers continue to use `from src.i18n import …`
without modification.

### Added
- `src/i18n/__init__.py` — re-exports the public API plus 5 engine
  internals (`EN_MESSAGES`, `ZH_MESSAGES`, `_ZH_EXPLICIT`,
  `_humanize_key_en`, `_humanize_key_zh`) needed by
  `scripts/audit_i18n_usage.py` and `tests/test_i18n_quality.py`.
- `src/i18n/engine.py` — pure engine code (state, humanize, translate,
  build_messages, public API).
- `src/i18n/data/zh_explicit.json` — 1432 keys, merged from a
  four-stage in-code merge (initial literal + 3 individual patches +
  2 `.update()` blocks).
- `src/i18n/data/token_map_en.json` (115 entries),
  `src/i18n/data/token_map_zh.json` (306 entries).
- `src/i18n/data/phrase_overrides.json` (32 entries).
- `src/i18n/.gitignore` — un-ignores `data/` against the root
  `.gitignore`'s blanket exclusion.

### Changed
- `tests/test_reader_guide_render.py` — monkeypatch target updated to
  `src.i18n.engine` (the test patches private symbols `_build_messages`,
  `EN_MESSAGES`, `_normalized_en_messages`).
- `scripts/audit_i18n_usage.py` — `I18N_SOURCE_FILES` entry updated
  from `SRC / "i18n.py"` to `SRC / "i18n" / "engine.py"`.

### Verified
- Tests: 824 passed, 1 skipped (back to pre-H4 baseline).
- i18n audit: 0 findings.
- mypy strict on the typed core: 0 errors.

## [3.21.0-code-review-fixes] — 2026-05-02

Resolves 24 of 27 findings from the 2026-05-01 全面 code review (H1–H3,
M1–M11, L1–L10). The remaining three high-impact items (H4 i18n extraction,
H5 GUI Blueprint split, H6 settings rename) are deferred to dedicated
sub-plans. Final test count: 824 passed, 1 skipped; mypy strict-clean on
the typed core; matplotlib glyph-missing warnings reduced from 20 to 0.

### Added
- `src/cli/_render.py` — TUI / terminal helpers relocated from `utils.py`
  (`Colors`, `safe_input`, `draw_panel`, `draw_table`, `Spinner`,
  `format_unit`, `get_terminal_width`, …).
- `src/cli/_runtime.py` — shared `run_daemon_loop`, `run_gui_only`,
  `run_daemon_with_gui` so the legacy argparse path and the click
  subcommands stop duplicating daemon-startup logic.
- `src/report/rules/` — per-rule subpackage (`_base` + `r01`–`r05`).
- `src/static/fonts/NotoSansCJKtc-Regular.otf` — bundled CJK font
  (SIL OFL 1.1, see `src/static/fonts/LICENSE-NotoSansCJK.txt`) so
  matplotlib chart PNGs render Chinese without OS-level font installs.
- `src/py.typed` (PEP 561 marker) and `mypy.ini` (lenient defaults,
  `disallow_untyped_defs` on `api_client`, `analyzer`, `reporter`).
- `POST /api/cache/retention/run` — manual retention sweep endpoint.
- `tests/conftest.py` shared fixtures (`header_client`, `temp_config_file`,
  `app_persistent`, `client`).
- 8 split GUI-test files (`test_gui_auth`, `test_gui_event_viewer`,
  `test_gui_quarantine`, `test_gui_ip_allowlist`, `test_gui_alert_plugins`,
  `test_gui_dashboard`, `test_gui_rules`, `test_gui_misc`) replacing the
  1325-line `test_gui_security.py`.

### Changed
- **Authentication**: an authenticated session is now sufficient for
  credential / settings changes; `old_password` is no longer required.
  `PasswordChangeForm` removed; the CLI `web_gui_security_menu` (option 1)
  is the canonical forgot-password recovery path.
- **First-run UX**: default admin password is `illumio` with a
  must-change banner and a forced inline change on first login.
- Configuration split: `alerts` payload moves to
  `config/alerts.json` (auto-derived sibling of `config.json`),
  added to `.gitignore`.
- CSP relaxed: `style-src 'unsafe-inline'` enabled (no nonce, since
  any nonce in CSP Level 3 suppresses `unsafe-inline`); Montserrat
  font bundled locally.
- `src/main.py` daemon branches now delegate to `src.cli._runtime`.
- `src/utils.py` shrunk from 525 lines to a thin re-export shim.
- `src/report/rules_engine.py` shrunk from 1076 lines (rules moved
  to `src/report/rules/`); kept as a backwards-compat re-export shim.
- `setup_logger` moved to `src/loguru_config.py`.
- `print()` calls in `src/analyzer.py` and `src/reporter.py` replaced
  with the `loguru` logger.
- Type hints added across `src/api_client.py` (49 defs),
  `src/analyzer.py` (17), and `src/reporter.py` (23) — every `def`
  passes `disallow_untyped_defs`.

### Fixed
- **H1** Constant-time login (no username enumeration).
- **H3** Stop leaking exception strings to API clients.
- **L1** `secret_key` empty-string fallback now uses `or` to keep a
  generated default.
- **L4** Loguru sink-level secret redaction.
- **M1** Inline `onclick` handlers replaced with delegated
  dispatcher (CSP cleanup, change/input/keydown follow-up).
- **M2** `rule-scheduler.js` now uses the DOM API; `jsStr` removed.
- **M3** `BuiltinSSLAdapter` receives the hardened SSL context at
  construction time.
- **M7** Bare `except Exception: pass` blocks in `src/gui/__init__.py`
  now log silenced exceptions.
- **M8** `/api/logout` requires a CSRF token.
- **L2** Initial password banner shown once at startup, then erased.
- **L3** Graceful shutdown via SIGINT (replaces `os._exit`).
- **L6** Mark SIEM `TestResult` dataclass as not-a-test for pytest
  collection.
- **L5** Alert templates (`line_digest`, `mail_wrapper`) honour i18n.
- SIEM forwarder promoted to GA with inline-enqueue ingest path.
- GUI re-POST of masked secrets no longer overwrites the real value.
- Integrations Overview auto-renders; TLS-warn spam suppressed.
- `tests/test_api_client.py` — `update_label_cache` stubbed in
  `setUp` so cache-miss tests stay offline (pre-existing flaky on
  `main`, fixed as a hot-fix during the Batch 5 run).

### Deferred
- **H2** A previous attempt that re-introduced `old_password`
  enforcement was reversed once the simpler authenticated-session
  policy was adopted.
- **H4** `src/i18n.py` JSON extraction (~2300 lines) — sub-plan needed.
- **H5** `src/gui/__init__.py` Blueprint split (~3700 lines) — sub-plan
  needed.
- **H6** `src/settings.py` → `src/cli/menus/*` rename (~2200 lines)
  — sub-plan needed.

### Out-of-plan items completed on this branch
SIEM forwarder GA, Montserrat local bundling, CSP `style-src` policy
adjustments, Integrations Overview auto-render, `alerts.json` split
+ gitignore, default-admin first-run UX, cache-retention endpoint.
