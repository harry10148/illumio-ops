-- Which counting of traffic records a report's key numbers were made by (services/reports/method.py COUNTING).
-- NULL: the counting before 6.18.0, or a report whose period began before the store had judged its traffic again.
-- A report that reads traffic compares only with numbers counted as it counts; clearing the collected data rebuilds
-- the flow database but keeps these, so the mark has to be here.
ALTER TABLE report_kpi_history ADD COLUMN counting TEXT;
