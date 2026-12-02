-- ФАЗА 3: регистри и годишна архива (Архива Б).
-- Регистрите остануваат во Google Drive; апликацијата ги чита (СИНХРОНИЗАЦИЈА, само читање)
-- или само ги знае (НАДВОРЕШЕН). Огледалните редови од отворен период се освежуваат при
-- секоја синхронизација; редовите од затворен период се заклучени и не се менуваат.

CREATE TABLE registers (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name              text NOT NULL UNIQUE CHECK (btrim(name) <> ''),
  standard          text NOT NULL CHECK (standard IN ('ifs', 'globalgap')),
  mode              text NOT NULL CHECK (mode IN ('external', 'sync')),
  restricted        boolean NOT NULL DEFAULT false,      -- на пр. здравствени книшки
  document_id       bigint REFERENCES documents(id),     -- документот што го регулира
  date_column       text,                                -- „датум на настанување“; го избира човек
  status_column     text,
  responsible_column text,
  closed_column     text,                                -- празно = отворена ставка
  note              text,
  created_by        bigint REFERENCES users(id),
  created_at        timestamptz NOT NULL DEFAULT now()
);

-- Еден таб на една датотека е извор на најмногу еден регистар (точка 30.2).
-- sheet_title '*' = сите табови со истото заглавие (на пр. таб по месец).
CREATE TABLE register_sources (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  register_id     bigint NOT NULL REFERENCES registers(id),
  drive_file_id   text NOT NULL,
  file_name       text NOT NULL,
  path            text,
  sheet_title     text NOT NULL,
  header_row      integer CHECK (header_row BETWEEN 1 AND 100),
  last_synced_at  timestamptz,
  last_rows       integer,
  last_error      text,
  UNIQUE (drive_file_id, sheet_title)
);

-- Затворен период по стандард (Архива Б). Постои само откако е одобрено затворањето.
CREATE TABLE periods (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  standard    text NOT NULL CHECK (standard IN ('ifs', 'globalgap')),
  label       text NOT NULL,
  start_date  date NOT NULL,
  end_date    date NOT NULL CHECK (end_date > start_date),
  report      jsonb NOT NULL,
  note        text,
  closed_by   bigint NOT NULL REFERENCES users(id),
  closed_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (standard, start_date)
);

CREATE TABLE register_records (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  register_id   bigint NOT NULL REFERENCES registers(id),
  source_id     bigint NOT NULL REFERENCES register_sources(id),
  sheet_title   text NOT NULL,
  row_number    integer NOT NULL,
  cells         jsonb NOT NULL,
  occurred_on   date,                 -- NULL: „без датум“, не се крие
  status        text,
  responsible   text,
  closed_value  text,
  period_id     bigint REFERENCES periods(id),   -- поставено при затворање: заклучен ред
  synced_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX register_records_reg_idx ON register_records (register_id, occurred_on);

-- Замрзната копија на регистарот за затворениот период (xlsx во stored_files, SHA-256).
CREATE TABLE register_period_files (
  period_id   bigint NOT NULL REFERENCES periods(id),
  register_id bigint NOT NULL REFERENCES registers(id),
  sha256      text NOT NULL REFERENCES stored_files(sha256),
  row_count   integer NOT NULL,
  PRIMARY KEY (period_id, register_id)
);

-- Промена во Drive на ред од затворен период: не се применува, туку станува известување.
CREATE TABLE register_notices (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  register_id   bigint NOT NULL REFERENCES registers(id),
  period_id     bigint NOT NULL REFERENCES periods(id),
  detail        text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  closed_by     bigint REFERENCES users(id),
  closed_at     timestamptz,
  close_comment text,
  CHECK ((status = 'closed') = (closed_by IS NOT NULL AND closed_at IS NOT NULL
                                AND btrim(coalesce(close_comment, '')) <> ''))
);
CREATE UNIQUE INDEX register_notices_one_open ON register_notices (register_id, period_id) WHERE status = 'open';

CREATE FUNCTION registers_locked() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'register_records' THEN
    IF OLD.period_id IS NOT NULL THEN
      RAISE EXCEPTION 'Редот е од затворен период и е заклучен.' USING ERRCODE = 'P0001';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  END IF;
  IF TG_TABLE_NAME = 'register_notices' THEN
    IF TG_OP = 'DELETE' OR OLD.status = 'closed' THEN
      RAISE EXCEPTION 'Известувањата не се бришат, а затвореното не се менува.' USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'Затворените периоди и замрзнатите копии не се менуваат ни бришат (%).', TG_OP
    USING ERRCODE = 'P0001';
END $$;
CREATE TRIGGER register_records_locked BEFORE UPDATE OR DELETE ON register_records
  FOR EACH ROW EXECUTE FUNCTION registers_locked();
CREATE TRIGGER periods_locked BEFORE UPDATE OR DELETE ON periods
  FOR EACH ROW EXECUTE FUNCTION registers_locked();
CREATE TRIGGER register_period_files_locked BEFORE UPDATE OR DELETE ON register_period_files
  FOR EACH ROW EXECUTE FUNCTION registers_locked();
CREATE TRIGGER register_notices_locked BEFORE UPDATE OR DELETE ON register_notices
  FOR EACH ROW EXECUTE FUNCTION registers_locked();

-- Годишното затворање го одобрува раководството (одлука на ревизорот, 01.12.2026):
-- Quality Manager повеќе нема одобрување/архивирање во Годишна архива.
UPDATE role_permissions rp SET can_approve = false, can_archive = false
  FROM roles r WHERE r.id = rp.role_id AND r.code = 'quality_manager' AND rp.module_code = 'annual_archive';
