-- 0002_discovery — ФАЗА 1
-- Initial System Discovery: снимка на Google Drive и Master Mapping (само читање)
-- и интеграциски извештај што корисникот го потврдува.

CREATE TABLE discovery_runs (
  id                     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  status                 text NOT NULL
                         CHECK (status IN ('queued', 'running', 'completed', 'failed', 'interrupted')),
  started_by             bigint REFERENCES users(id),
  created_at             timestamptz NOT NULL DEFAULT now(),
  started_at             timestamptz,
  finished_at            timestamptz,
  heartbeat_at           timestamptz,
  progress               jsonb NOT NULL DEFAULT '{}'::jsonb,
  root_folder_id         text NOT NULL,
  root_folder_name       text,
  master_mapping_file_id text,
  params                 jsonb NOT NULL DEFAULT '{}'::jsonb,
  stats                  jsonb NOT NULL DEFAULT '{}'::jsonb,
  error                  text,
  approved_by            bigint REFERENCES users(id),
  approved_at            timestamptz,
  approval_note          text,
  CHECK ((approved_at IS NULL) = (approved_by IS NULL)),
  CHECK (approved_at IS NULL OR status = 'completed')
);
CREATE INDEX discovery_runs_created_idx ON discovery_runs (created_at DESC);
-- Најмногу едно Discovery во исто време.
CREATE UNIQUE INDEX discovery_one_active ON discovery_runs ((true))
  WHERE status IN ('queued', 'running');

-- Завршените извештаи не се менуваат (дозволено е само одобрување),
-- а одобрените се целосно заклучени.
CREATE FUNCTION discovery_runs_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Discovery извештаите не се бришат.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.approved_at IS NOT NULL THEN
    RAISE EXCEPTION 'Одобрен Discovery извештај не може да се менува.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status IN ('completed', 'failed', 'interrupted') AND (
       NEW.status IS DISTINCT FROM OLD.status
    OR NEW.stats IS DISTINCT FROM OLD.stats
    OR NEW.params IS DISTINCT FROM OLD.params
    OR NEW.root_folder_id IS DISTINCT FROM OLD.root_folder_id
    OR NEW.master_mapping_file_id IS DISTINCT FROM OLD.master_mapping_file_id
    OR NEW.started_at IS DISTINCT FROM OLD.started_at
    OR NEW.finished_at IS DISTINCT FROM OLD.finished_at
    OR NEW.error IS DISTINCT FROM OLD.error) THEN
    RAISE EXCEPTION 'Завршен Discovery извештај не може да се менува; дозволено е само одобрување.'
      USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER discovery_runs_guard BEFORE UPDATE OR DELETE ON discovery_runs
  FOR EACH ROW EXECUTE FUNCTION discovery_runs_guard();

-- Секоја датотека и фолдер пронајдени под коренот (снимка во моментот на читање).
CREATE TABLE discovery_items (
  id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id             bigint NOT NULL REFERENCES discovery_runs(id),
  drive_file_id      text NOT NULL,
  parent_drive_id    text,
  name               text NOT NULL,
  mime_type          text NOT NULL,
  kind               text NOT NULL,
  path               text NOT NULL,
  depth              integer NOT NULL,
  size_bytes         bigint,
  md5                text,
  drive_version      bigint,
  head_revision_id   text,
  modified_at        timestamptz,
  created_at_drive   timestamptz,
  web_view_link      text,
  owner_email        text,
  last_modified_by   text,
  shortcut_target_id text,
  shared_drive_id    text,
  extracted_code     text,
  category           text,
  profile            jsonb,
  error              text,
  UNIQUE (run_id, drive_file_id)
);
CREATE INDEX discovery_items_run_kind_idx ON discovery_items (run_id, kind);

-- Редовите од Master Mapping и резултатот од поврзувањето со документите.
CREATE TABLE discovery_mapping_rows (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id                bigint NOT NULL REFERENCES discovery_runs(id),
  sheet_title           text NOT NULL,
  row_number            integer NOT NULL,
  cells                 jsonb NOT NULL,
  links                 jsonb NOT NULL DEFAULT '[]'::jsonb,
  code                  text,
  title                 text,
  doc_type              text,
  standard              text,
  version               text,
  responsible           text,
  status                text,
  match_status          text NOT NULL CHECK (match_status IN
                          ('link', 'code', 'title', 'ambiguous', 'outside_root',
                           'inaccessible', 'not_found', 'no_key')),
  matched_drive_file_id text,
  candidates            jsonb NOT NULL DEFAULT '[]'::jsonb,
  note                  text,
  UNIQUE (run_id, sheet_title, row_number)
);

CREATE TABLE discovery_findings (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id          bigint NOT NULL REFERENCES discovery_runs(id),
  category        text NOT NULL,
  severity        text NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
  title           text NOT NULL,
  detail          text,
  drive_file_ids  text[] NOT NULL DEFAULT '{}',
  mapping_row_ids bigint[] NOT NULL DEFAULT '{}',
  data            jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX discovery_findings_run_cat_idx ON discovery_findings (run_id, category);

-- Резултатите се пишуваат само додека Discovery трае; потоа се заклучени.
CREATE FUNCTION discovery_child_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  rid bigint;
  st  text;
BEGIN
  IF TG_OP = 'DELETE' THEN
    rid := OLD.run_id;
  ELSE
    rid := NEW.run_id;
  END IF;
  SELECT status INTO st FROM discovery_runs WHERE id = rid;
  IF st IS DISTINCT FROM 'running' THEN
    RAISE EXCEPTION 'Резултатите на Discovery се заклучени по завршувањето.' USING ERRCODE = 'P0001';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER discovery_items_guard BEFORE INSERT OR UPDATE OR DELETE ON discovery_items
  FOR EACH ROW EXECUTE FUNCTION discovery_child_guard();
CREATE TRIGGER discovery_mapping_rows_guard BEFORE INSERT OR UPDATE OR DELETE ON discovery_mapping_rows
  FOR EACH ROW EXECUTE FUNCTION discovery_child_guard();
CREATE TRIGGER discovery_findings_guard BEFORE INSERT OR UPDATE OR DELETE ON discovery_findings
  FOR EACH ROW EXECUTE FUNCTION discovery_child_guard();
