-- ФАЗА 2: две Master Mapping табели (IFS Food v8 и GlobalG.A.P.).
-- Секој ред и секое преземање го памети изворот. Постојните редови се од
-- единствената мапа досега, која е IFS. ALTER TABLE не ги активира тригерите
-- по ред, па заклучените Discovery резултати остануваат непроменети.

ALTER TABLE discovery_mapping_rows
  ADD COLUMN source text NOT NULL DEFAULT 'ifs' CHECK (source IN ('ifs', 'globalgap'));
-- Двете табели може да имаат таб со исто име и ист број на ред.
ALTER TABLE discovery_mapping_rows DROP CONSTRAINT discovery_mapping_rows_run_id_sheet_title_row_number_key;
ALTER TABLE discovery_mapping_rows ADD UNIQUE (run_id, source, sheet_title, row_number);

ALTER TABLE master_mapping_entries
  ADD COLUMN source text NOT NULL DEFAULT 'ifs' CHECK (source IN ('ifs', 'globalgap'));
ALTER TABLE master_mapping_entries DROP CONSTRAINT master_mapping_entries_discovery_run_id_sheet_title_sheet_r_key;
ALTER TABLE master_mapping_entries ADD UNIQUE (discovery_run_id, source, sheet_title, sheet_row);
