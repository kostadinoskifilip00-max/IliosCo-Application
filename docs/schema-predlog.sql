-- =============================================================================
-- ILIOS стандарди — ПРЕДЛОГ-ШЕМА ЗА ФАЗИТЕ 2–9 (за одобрување во ФАЗА 1)
-- =============================================================================
-- Ова НЕ е миграција и апликацијата не ја применува. Се надоврзува на
-- app/migrations/0001_core.sql, 0002_discovery.sql и 0003_document_control.sql.
-- Секоја фаза добива сопствена миграција изведена од овој предлог, по одобрување;
-- делот за документи веќе е изграден (0003).
--
-- Правилата од точка 30 се спроведуваат во базата:
--   * најмногу една активна верзија по документ;
--   * записите покажуваат кон верзијата на документот важечка при извршување;
--   * Master Mapping = поглед само врз активните верзии; апликацијата е главна,
--     а Google Sheet-от го запишува само таа, без тивко бришење на рачни измени;
--   * замрзнатите копии и доказите се зачувани во базата и не се менуваат;
--   * Архива А и Архива Б се погледи, не копии;
--   * записите од затворена година се заклучени; корекција = нова верзија;
--   * еден Drive фајл/таб е извор на најмногу еден регистар;
--   * отворените CAPA не се архивираат при годишно затворање;
--   * AI предлог не станува официјален резултат без човечка потврда.
-- Тестови: docs/schema-predlog-tests.sql
-- =============================================================================

-- ---------------------------------------------------------------- стандарди
CREATE TABLE standards (
  code        text PRIMARY KEY CHECK (code IN ('IFS', 'GLOBALGAP')),
  name        text NOT NULL,
  version     text NOT NULL,              -- на пр. „v8“, „IFA v6 GFS“ — го внесува ILIOS
  is_active   boolean NOT NULL DEFAULT true
);

-- Барањата/клаузулите се внесуваат или увезуваат од лиценцираната копија на ILIOS.
-- Апликацијата не содржи и не измислува текст од стандардите.
CREATE TABLE standard_requirements (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  standard_code text NOT NULL REFERENCES standards(code),
  ref           text NOT NULL,            -- на пр. „4.2.1“ или „AF 1.1“
  title         text NOT NULL,
  source_note   text NOT NULL,            -- од каде е внесено (документ, страница)
  verified_by   bigint REFERENCES users(id),
  verified_at   timestamptz,
  UNIQUE (standard_code, ref),
  CHECK ((verified_at IS NULL) = (verified_by IS NULL))
);

-- ---------------------------------------------------------------- документи (изградено)
-- Зачуваните датотеки (stored_files), документите, верзиите, датотеките на
-- верзиите, master_mapping_entries и погледите v_master_mapping и
-- v_archive_superseded се изградени во app/migrations/0003_document_control.sql
-- (ФАЗА 2, прв дел). Разлики од првичниот предлог, што произлегоа од изградбата:
--   * кодот и видот на документот се незадолжителни: Master Mapping има редови без код;
--   * стандардот е 'ifs' | 'globalgap' | 'both' додека не дојде табелата standards;
--   * activate_document_version(верзија, датум) не пишува во audit_log: записот го
--     прави апликацијата, за да остане точен SHA-256 синџирот;
--   * тригер ги дозволува само дозволените премини на статус, а затворената верзија
--     (заменета, повлечена, откажана) не се менува; нов статус „откажана“ за нацрт;
--   * замрзнатата копија и отпечатокот на содржината (md5, ревизија, време на
--     измена) се фиксни штом копијата е зачувана;
--   * потеклото (master_mapping_entries) е врзано за потврдениот Discovery и редот.

-- ---------------------------------------------------------------- Master Mapping
-- Одлука од 01.12.2026: апликацијата е главна за Master Mapping.
-- Важечкиот список е погледот v_master_mapping. Google Sheet-от останува како
-- преглед за тимот и аудиторите, а го запишува само апликацијата (апликација → Sheet).
-- Тоа е единствената датотека во Drive во која апликацијата запишува;
-- документите во Drive не ги менува, не ги преместува и не ги брише.

-- master_mapping_entries (потекло на документот) е во миграцијата 0003.

-- Секое запишување во Sheet-от. „cutover“ е преминот: пред него Sheet-от е главен,
-- по него апликацијата. Пред секое запишување се чува копија од Sheet-от.
CREATE TABLE master_mapping_sync_runs (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind                  text NOT NULL CHECK (kind IN ('cutover', 'sync')),
  sheet_file_id         text NOT NULL,
  sheet_title           text NOT NULL,
  status                text NOT NULL DEFAULT 'running'
                        CHECK (status IN ('running', 'completed', 'failed', 'blocked_by_drift')),
  rows_written          integer NOT NULL DEFAULT 0 CHECK (rows_written >= 0),
  sheet_snapshot_sha256 text REFERENCES stored_files(sha256),
  error                 text,
  started_by            bigint REFERENCES users(id),
  started_at            timestamptz NOT NULL DEFAULT now(),
  finished_at           timestamptz,
  CHECK (status = 'running' OR finished_at IS NOT NULL),
  CHECK (status <> 'completed' OR sheet_snapshot_sha256 IS NOT NULL)
);
CREATE UNIQUE INDEX mm_sync_one_running ON master_mapping_sync_runs ((true)) WHERE status = 'running';
CREATE UNIQUE INDEX mm_sync_one_cutover ON master_mapping_sync_runs ((true))
  WHERE kind = 'cutover' AND status = 'completed';

-- Што апликацијата последно запишала во секој ред (за откривање рачни измени во Sheet-от).
CREATE TABLE master_mapping_sheet_rows (
  document_id     bigint PRIMARY KEY REFERENCES documents(id),
  sheet_row       integer NOT NULL UNIQUE CHECK (sheet_row >= 2),
  values_written  jsonb NOT NULL,
  values_sha256   text NOT NULL CHECK (values_sha256 ~ '^[0-9a-f]{64}$'),
  sync_run_id     bigint NOT NULL REFERENCES master_mapping_sync_runs(id)
);

-- Рачна измена во Sheet-от не се брише тивко: се евидентира и чека одлука
-- (да се прифати како барање за промена во апликацијата или да се презапише).
CREATE TABLE master_mapping_drifts (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  sync_run_id  bigint NOT NULL REFERENCES master_mapping_sync_runs(id),
  document_id  bigint REFERENCES documents(id),     -- NULL = ред што апликацијата не го запишала
  sheet_row    integer NOT NULL,
  expected     jsonb,
  found        jsonb NOT NULL,
  resolution   text CHECK (resolution IN ('accepted_as_change', 'overwritten', 'ignored')),
  resolved_by  bigint REFERENCES users(id),
  resolved_at  timestamptz,
  note         text,
  CHECK ((resolution IS NULL) = (resolved_by IS NULL)),
  CHECK ((resolution IS NULL) = (resolved_at IS NULL))
);

-- Ништо не се запишува во Sheet-от додека има нерешени рачни измени,
-- и запишувањето е можно само во тек на запишување (run со статус „running“).
CREATE FUNCTION master_mapping_write_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM master_mapping_drifts WHERE resolution IS NULL) THEN
    RAISE EXCEPTION 'Има нерешени рачни измени во Master Mapping Sheet-от; прво одлучете за нив.'
      USING ERRCODE = 'P0001';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM master_mapping_sync_runs WHERE id = NEW.sync_run_id AND status = 'running') THEN
    RAISE EXCEPTION 'Редот може да се запише само во тек на запишување во Sheet-от.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER master_mapping_sheet_rows_guard BEFORE INSERT OR UPDATE ON master_mapping_sheet_rows
  FOR EACH ROW EXECUTE FUNCTION master_mapping_write_guard();

CREATE TABLE document_requirement_links (
  document_id    bigint NOT NULL REFERENCES documents(id),
  requirement_id bigint NOT NULL REFERENCES standard_requirements(id),
  confirmed_by   bigint NOT NULL REFERENCES users(id),   -- нема поврзување без потврда
  confirmed_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (document_id, requirement_id)
);

-- ---------------------------------------------------------------- години (Архива Б)
CREATE TABLE periods (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  standard_code text NOT NULL REFERENCES standards(code),
  year          integer NOT NULL CHECK (year BETWEEN 2000 AND 2100),
  status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closing', 'closed')),
  closed_at     timestamptz,
  closed_by     bigint REFERENCES users(id),
  UNIQUE (standard_code, year),
  CHECK ((status = 'closed') = (closed_at IS NOT NULL AND closed_by IS NOT NULL))
);

CREATE FUNCTION period_is_closed(p_standard text, p_year integer) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT status = 'closed' FROM periods WHERE standard_code = p_standard AND year = p_year), false)
$$;

-- ---------------------------------------------------------------- регистри
CREATE TABLE registers (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  code              text NOT NULL UNIQUE,
  name              text NOT NULL,
  standard_code     text REFERENCES standards(code),
  mode              text NOT NULL CHECK (mode IN ('EXTERNAL', 'MIRROR', 'MIGRATED')),
  governing_document_id bigint REFERENCES documents(id),
  mode_approved_by  bigint NOT NULL REFERENCES users(id),
  mode_approved_at  timestamptz NOT NULL DEFAULT now(),
  migrated_at       timestamptz,
  CHECK ((mode = 'MIGRATED') = (migrated_at IS NOT NULL))
);

-- Еден Drive фајл (и таб) е извор на најмногу еден регистар → нема паралелни регистри.
CREATE TABLE register_sources (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  register_id   bigint NOT NULL UNIQUE REFERENCES registers(id),
  drive_file_id text NOT NULL,
  sheet_title   text NOT NULL DEFAULT '',
  frozen        boolean NOT NULL DEFAULT false,   -- true по миграција: Sheet-от останува само за читање
  UNIQUE (drive_file_id, sheet_title)
);

CREATE TABLE register_records (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  register_id         bigint NOT NULL REFERENCES registers(id),
  record_no           text NOT NULL,
  occurred_on         date NOT NULL,
  year                integer GENERATED ALWAYS AS (extract(year FROM occurred_on)::integer) STORED,
  standard_code       text NOT NULL REFERENCES standards(code),
  status              text NOT NULL CHECK (status IN ('draft', 'completed', 'void')),
  responsible_user_id bigint REFERENCES users(id),
  activity_type       text,
  record_type         text,
  department          text,
  document_version_id bigint REFERENCES document_versions(id),   -- верзијата важечка при извршување
  data                jsonb NOT NULL DEFAULT '{}'::jsonb,
  source_row_ref      text,                -- за MIRROR: таб и ред во Sheet-от
  created_at          timestamptz NOT NULL DEFAULT now(),
  created_by          bigint REFERENCES users(id),
  UNIQUE (register_id, record_no)
);
CREATE INDEX register_records_filter_idx ON register_records (register_id, year, status);

-- Корекциите се нови верзии; оригиналот останува (точка 26).
CREATE TABLE register_record_versions (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  record_id     bigint NOT NULL REFERENCES register_records(id),
  version_no    integer NOT NULL,
  data          jsonb NOT NULL,
  reason        text NOT NULL CHECK (length(btrim(reason)) > 0),
  changed_by    bigint NOT NULL REFERENCES users(id),
  approved_by   bigint REFERENCES users(id),
  changed_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (record_id, version_no)
);

CREATE FUNCTION register_records_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    -- генерираната колона year уште не е пресметана во BEFORE тригер
    IF period_is_closed(NEW.standard_code, extract(year FROM NEW.occurred_on)::integer) THEN
      RAISE EXCEPTION 'Годината % е затворена: нов запис не може да се додаде.',
        extract(year FROM NEW.occurred_on)::integer USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Записите не се бришат; поништете го записот со статус „void“ и причина.'
      USING ERRCODE = 'P0001';
  END IF;
  IF period_is_closed(OLD.standard_code, OLD.year) THEN
    RAISE EXCEPTION 'Годината % е затворена: записот е заклучен. Корекција само како нова верзија.',
      OLD.year USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status = 'completed' AND NEW.data IS DISTINCT FROM OLD.data THEN
    RAISE EXCEPTION 'Завршен запис не се препишува; внесете корекција (нова верзија) со причина.'
      USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER register_records_guard BEFORE INSERT OR UPDATE OR DELETE ON register_records
  FOR EACH ROW EXECUTE FUNCTION register_records_guard();

-- Корекција на запис во затворена година бара одобрение.
CREATE FUNCTION register_record_versions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r register_records;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'Верзиите на записите се само за додавање.' USING ERRCODE = 'P0001';
  END IF;
  SELECT * INTO r FROM register_records WHERE id = NEW.record_id;
  IF period_is_closed(r.standard_code, r.year) AND NEW.approved_by IS NULL THEN
    RAISE EXCEPTION 'Корекција во затворена година бара одобрение.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER register_record_versions_guard BEFORE INSERT OR UPDATE OR DELETE ON register_record_versions
  FOR EACH ROW EXECUTE FUNCTION register_record_versions_guard();

-- Архива Б: записи од затворени години.
CREATE VIEW v_archive_annual AS
SELECT r.*, p.closed_at
  FROM register_records r
  JOIN periods p ON p.standard_code = r.standard_code AND p.year = r.year AND p.status = 'closed';

-- Доказ = линк кон оригинал во Drive или датотека зачувана во базата (или двете).
CREATE TABLE evidence_files (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  entity_type   text NOT NULL,            -- register_record, capa_action, audit_finding, lab_analysis …
  entity_id     bigint NOT NULL,
  drive_file_id text,
  sha256        text REFERENCES stored_files(sha256),
  file_name     text NOT NULL,
  uploaded_by   bigint NOT NULL REFERENCES users(id),
  uploaded_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (drive_file_id IS NOT NULL OR sha256 IS NOT NULL)
);
CREATE INDEX evidence_files_entity_idx ON evidence_files (entity_type, entity_id);

-- ---------------------------------------------------------------- активности и задачи
CREATE TABLE activity_definitions (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name                  text NOT NULL,
  description           text,
  document_id           bigint NOT NULL REFERENCES documents(id),     -- документот што ја регулира
  standard_code         text REFERENCES standards(code),
  responsible_user_id   bigint REFERENCES users(id),
  periodicity           text NOT NULL,      -- iCalendar RRULE (на пр. FREQ=MONTHLY;BYMONTHDAY=1)
  periodicity_source    text NOT NULL,      -- каде во документот пишува периодичноста (без претпоставки)
  required_evidence     text,
  register_id           bigint REFERENCES registers(id),
  is_active             boolean NOT NULL DEFAULT false,               -- се вклучува по потврда
  confirmed_by          bigint REFERENCES users(id),
  CHECK (NOT is_active OR confirmed_by IS NOT NULL)
);

CREATE TABLE activity_occurrences (
  id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  activity_id           bigint NOT NULL REFERENCES activity_definitions(id),
  due_on                date NOT NULL,
  status                text NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'done', 'overdue', 'cancelled')),
  document_version_id   bigint REFERENCES document_versions(id),
  record_id             bigint REFERENCES register_records(id),
  carried_over_from_year integer,
  UNIQUE (activity_id, due_on)
);

CREATE TABLE tasks (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  occurrence_id       bigint REFERENCES activity_occurrences(id),
  title               text NOT NULL,
  assignee_user_id    bigint NOT NULL REFERENCES users(id),
  due_on              date NOT NULL,
  status              text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
  created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE notifications (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id       bigint NOT NULL REFERENCES users(id),
  task_id       bigint REFERENCES tasks(id),
  kind          text NOT NULL,
  message       text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  read_at       timestamptz,
  emailed_at    timestamptz
);

-- ---------------------------------------------------------------- набавки и добавувачи
CREATE TABLE suppliers (
  id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name               text NOT NULL,
  approval_status    text NOT NULL CHECK (approval_status IN ('candidate', 'approved', 'conditional', 'blocked')),
  reevaluation_due   date,
  register_record_id bigint REFERENCES register_records(id)
);

CREATE TABLE supplier_evaluations (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  supplier_id         bigint NOT NULL REFERENCES suppliers(id),
  evaluated_on        date NOT NULL,
  kind                text NOT NULL CHECK (kind IN ('initial', 'periodic')),
  score               numeric(6, 2),
  result              text NOT NULL,
  document_version_id bigint NOT NULL REFERENCES document_versions(id),   -- критериумите од важечката процедура
  evaluated_by        bigint NOT NULL REFERENCES users(id)
);

CREATE TABLE purchase_requests (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  requested_by    bigint NOT NULL REFERENCES users(id),
  requested_on    date NOT NULL,
  item            text NOT NULL,
  quantity        numeric(14, 3) NOT NULL CHECK (quantity > 0),
  unit            text NOT NULL,
  reason          text NOT NULL,
  supplier_id     bigint REFERENCES suppliers(id),
  status          text NOT NULL CHECK (status IN ('requested', 'approved', 'rejected', 'ordered', 'received')),
  approved_by     bigint REFERENCES users(id),
  CHECK (status NOT IN ('approved', 'ordered', 'received') OR approved_by IS NOT NULL)
);

CREATE TABLE receipts (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  purchase_request_id bigint REFERENCES purchase_requests(id),
  received_on         date NOT NULL,
  supplier_id         bigint NOT NULL REFERENCES suppliers(id),
  item                text NOT NULL,
  quantity            numeric(14, 3) NOT NULL,
  documents_ok        boolean NOT NULL,
  conditions_ok       boolean NOT NULL,
  result              text NOT NULL CHECK (result IN ('accepted', 'conditional', 'rejected')),
  responsible_user_id bigint NOT NULL REFERENCES users(id),
  register_record_id  bigint REFERENCES register_records(id)
);

-- ---------------------------------------------------------------- лабораторија
-- Критериумите (референтни вредности) се внесуваат и одобруваат од човек.
CREATE TABLE lab_criteria (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  parameter     text NOT NULL,
  unit          text NOT NULL,
  min_value     numeric,
  max_value     numeric,
  source_note   text NOT NULL,            -- од кој пропис/документ е критериумот
  approved_by   bigint REFERENCES users(id),
  CHECK (min_value IS NOT NULL OR max_value IS NOT NULL)
);

CREATE TABLE lab_analyses (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  category         text NOT NULL CHECK (category IN ('water', 'soil', 'final_product', 'microbiology', 'swab', 'other')),
  sampled_on       date NOT NULL,
  analysed_on      date,
  laboratory       text NOT NULL,
  report_no        text,
  report_file_ref  text,                  -- оригиналниот извештај (PDF)
  register_record_id bigint REFERENCES register_records(id)
);

-- AI предлози: никогаш не се официјален резултат без потврда.
CREATE TABLE lab_extractions (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  analysis_id   bigint NOT NULL REFERENCES lab_analyses(id),
  payload       jsonb NOT NULL,
  model         text NOT NULL,
  status        text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'confirmed', 'rejected')),
  reviewed_by   bigint REFERENCES users(id),
  reviewed_at   timestamptz,
  CHECK (status = 'proposed' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))
);

CREATE TABLE lab_results (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  analysis_id   bigint NOT NULL REFERENCES lab_analyses(id),
  parameter     text NOT NULL,
  value_text    text NOT NULL,
  value_num     numeric,
  unit          text,
  source        text NOT NULL CHECK (source IN ('manual', 'ai_confirmed')),
  extraction_id bigint REFERENCES lab_extractions(id),
  criterion_id  bigint REFERENCES lab_criteria(id),
  conformity    text CHECK (conformity IN ('conforming', 'non_conforming')),
  confirmed_by  bigint NOT NULL REFERENCES users(id),
  CHECK (source = 'manual' OR extraction_id IS NOT NULL),
  CHECK (conformity IS NULL OR criterion_id IS NOT NULL)   -- нема оценка без критериум
);

CREATE FUNCTION lab_results_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE st text; crit_ok boolean;
BEGIN
  IF NEW.source = 'ai_confirmed' THEN
    SELECT status INTO st FROM lab_extractions WHERE id = NEW.extraction_id;
    IF st IS DISTINCT FROM 'confirmed' THEN
      RAISE EXCEPTION 'AI предлогот не е потврден од овластено лице.' USING ERRCODE = 'P0001';
    END IF;
  END IF;
  IF NEW.conformity IS NOT NULL THEN
    SELECT approved_by IS NOT NULL INTO crit_ok FROM lab_criteria WHERE id = NEW.criterion_id;
    IF NOT coalesce(crit_ok, false) THEN
      RAISE EXCEPTION 'Усогласеност не може да се оцени без одобрен критериум.' USING ERRCODE = 'P0001';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER lab_results_guard BEFORE INSERT OR UPDATE ON lab_results
  FOR EACH ROW EXECUTE FUNCTION lab_results_guard();

-- ---------------------------------------------------------------- аудити, неусогласености, CAPA
CREATE TABLE audits (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text NOT NULL CHECK (kind IN ('internal_control', 'internal_audit', 'external_audit')),
  standard_code text NOT NULL REFERENCES standards(code),
  planned_on    date NOT NULL,
  performed_on  date,
  lead_user_id  bigint REFERENCES users(id),
  checklist_document_version_id bigint REFERENCES document_versions(id)
);

CREATE TABLE audit_findings (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  audit_id      bigint NOT NULL REFERENCES audits(id),
  finding_no    text NOT NULL,
  description   text NOT NULL,
  classification text NOT NULL,
  responsible_user_id bigint REFERENCES users(id),
  due_on        date,
  status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  UNIQUE (audit_id, finding_no)
);

CREATE TABLE nonconformities (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  public_id       text NOT NULL UNIQUE,
  raised_on       date NOT NULL,
  year            integer GENERATED ALWAYS AS (extract(year FROM raised_on)::integer) STORED,
  standard_code   text NOT NULL REFERENCES standards(code),
  source          text NOT NULL,           -- аудит, приговор, лабораторија, интерна контрола …
  audit_finding_id bigint REFERENCES audit_findings(id),
  description     text NOT NULL,
  classification  text NOT NULL,
  root_cause      text,
  status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'closed')),
  closed_on       date,
  CHECK ((status = 'closed') = (closed_on IS NOT NULL))
);

CREATE TABLE capa_actions (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  nonconformity_id    bigint NOT NULL REFERENCES nonconformities(id),
  kind                text NOT NULL CHECK (kind IN ('corrective', 'preventive')),
  description         text NOT NULL,
  responsible_user_id bigint NOT NULL REFERENCES users(id),
  due_on              date NOT NULL,
  status              text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'verified', 'closed')),
  closed_on           date,
  carried_over_to_year integer,             -- годишно затворање: продолжува, не се архивира
  CHECK ((status = 'closed') = (closed_on IS NOT NULL))
);

CREATE TABLE effectiveness_checks (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  capa_action_id  bigint NOT NULL REFERENCES capa_actions(id),
  checked_on      date NOT NULL,
  effective       boolean NOT NULL,
  evidence_note   text NOT NULL,
  checked_by      bigint NOT NULL REFERENCES users(id)
);

-- Затворена CAPA во затворена година е заклучена; отворените се менуваат слободно.
CREATE FUNCTION capa_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE nc nonconformities;
BEGIN
  SELECT * INTO nc FROM nonconformities WHERE id = OLD.nonconformity_id;
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'CAPA не се брише.' USING ERRCODE = 'P0001';
  END IF;
  IF OLD.status = 'closed' AND period_is_closed(nc.standard_code, nc.year) THEN
    RAISE EXCEPTION 'Затворена CAPA од затворена година е заклучена.' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER capa_guard BEFORE UPDATE OR DELETE ON capa_actions
  FOR EACH ROW EXECUTE FUNCTION capa_guard();

-- ---------------------------------------------------------------- годишно затворање
CREATE TABLE annual_closings (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  period_id     bigint NOT NULL UNIQUE REFERENCES periods(id),
  prepared_by   bigint NOT NULL REFERENCES users(id),
  prepared_at   timestamptz NOT NULL DEFAULT now(),
  report        jsonb NOT NULL,            -- извештај за состојбата на годишниот циклус
  approved_by   bigint REFERENCES users(id),
  approved_at   timestamptz
);

CREATE TABLE annual_closing_checks (
  closing_id    bigint NOT NULL REFERENCES annual_closings(id),
  check_code    text NOT NULL,             -- open_activities, open_nc, open_capa, missing_records …
  count_found   integer NOT NULL,
  details       jsonb NOT NULL DEFAULT '[]'::jsonb,
  PRIMARY KEY (closing_id, check_code)
);

-- Затворање: бара одобрение; отворените CAPA продолжуваат во наредната година.
CREATE FUNCTION close_period(p_period bigint, p_user bigint) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  p periods;
  carried integer;
BEGIN
  SELECT * INTO p FROM periods WHERE id = p_period FOR UPDATE;
  IF p.status = 'closed' THEN
    RAISE EXCEPTION 'Годината е веќе затворена.' USING ERRCODE = 'P0001';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM annual_closings WHERE period_id = p_period AND approved_by IS NOT NULL) THEN
    RAISE EXCEPTION 'Годишното затворање бара одобрение од овластено лице.' USING ERRCODE = 'P0001';
  END IF;
  UPDATE capa_actions c SET carried_over_to_year = p.year + 1
    FROM nonconformities n
   WHERE n.id = c.nonconformity_id AND n.standard_code = p.standard_code AND n.year = p.year
     AND c.status <> 'closed';
  GET DIAGNOSTICS carried = ROW_COUNT;
  INSERT INTO periods (standard_code, year) VALUES (p.standard_code, p.year + 1)
    ON CONFLICT (standard_code, year) DO NOTHING;
  UPDATE periods SET status = 'closed', closed_at = now(), closed_by = p_user WHERE id = p_period;
  INSERT INTO audit_log (actor_user_id, action, entity_type, entity_id, summary)
  VALUES (p_user, 'period.closed', 'period', p_period::text,
          p.standard_code || ' ' || p.year || ': пренесени ' || carried || ' отворени CAPA');
  RETURN carried;
END $$;

-- ---------------------------------------------------------------- KPI
-- Секој KPI има методологија и извор (поглед/SQL над реалните записи).
-- Снимките ги пишува само функцијата за пресметка, никогаш рачно.
CREATE TABLE kpi_definitions (
  code          text PRIMARY KEY,
  name          text NOT NULL,
  methodology   text NOT NULL CHECK (length(btrim(methodology)) > 20),
  source_view   text NOT NULL,
  unit          text NOT NULL
);

CREATE TABLE kpi_snapshots (
  kpi_code      text NOT NULL REFERENCES kpi_definitions(code),
  period_start  date NOT NULL,
  period_end    date NOT NULL,
  value         numeric,
  computed_at   timestamptz NOT NULL DEFAULT now(),
  source_rows   integer NOT NULL,          -- колку записи учествувале
  PRIMARY KEY (kpi_code, period_start, period_end)
);

-- ---------------------------------------------------------------- GlobalG.A.P. (ФАЗА 9)
-- Табелите за парцели, култури, третмани, ѓубрење и наводнување се дефинираат
-- дури по Discovery, според реалниот опфат на сертификацијата на ILIOS.
-- Не се претпоставуваат дополнителни култури или активности.
