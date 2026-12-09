-- 6.19.0: the address/prefix of each workload's interfaces as the PCE lists them (a JSON list), so subnet broadcasts
-- are not listed as hosts to install a VEN on. NULL: the row predates the column — it is filled at the next inventory read.
ALTER TABLE workloads ADD COLUMN networks_json TEXT;
